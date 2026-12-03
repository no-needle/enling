# -*- coding: utf-8 -*-
"""抖店上架的飞书准备任务。网关后台查询，上架 Worker 只领取已准备的任务。"""

from __future__ import annotations

# json 保存任务参数，os 读取部署配置，Path 定位本地环境文件。
import json
import os
from pathlib import Path
# secrets 生成每次领取的唯一标识，datetime 计算租约和退避时间。
from secrets import token_hex
from datetime import timedelta

# python-dotenv 只读取配置，requests 提供可重试的 HTTP 错误类型。
from dotenv import dotenv_values
from requests import exceptions

from common.feishu.auth import FeishuApiError
from doudian.publish.feishu.load import (
    DoudianFeishuLoader,
    build_bitable_client,
    build_task_params_from_queue_task,
)

from . import store
from .db import (
    FEISHU_PREP_JOB, STATUS_FAIL, STATUS_OK, STATUS_PREP_RETRY, STATUS_QUEUED,
    STATUS_RUNNING, STATUS_SCHEDULED, STATUS_WAIT_UPSTREAM, session,
)
from .events import publish_task_event
from .schedule_util import format_iso, utc_now


def create_feishu_preparation(conn, **downstream):
    """将下游生成配置存入上游。查到完整商品前不创建下游任务。"""
    payload = downstream["payload"]
    previous = payload.get("channel_task")
    reference = dict(previous) if isinstance(previous, dict) else {}
    business = payload.get("task_param")
    business = business if isinstance(business, dict) else {}
    for key in ("record_id", "link_no", "channel", "shop"):
        value = payload.get(key) or business.get(key)
        if value:
            reference[key] = value
    return store.create_dispatch_task(
        conn, job=FEISHU_PREP_JOB,
        priority=downstream.get("priority", 0),
        payload={"downstream": downstream, "source": reference, "attempts": 0},
    )


def _apply_prepared_product(body, source, product, upstream_id):
    """只写商品查询结果，保留下游配置的店铺、账号和设备。"""
    body["task_param"] = product
    body["task_params"] = product
    body["upstream_task_id"] = upstream_id
    body["prepared_upstream_task_id"] = upstream_id
    body["record_id"] = source["record_id"]
    if isinstance(body.get("channel_task"), dict):
        body["channel_task"]["record_id"] = body["record_id"]


def _load_product(source):
    root = Path(__file__).resolve().parents[2]
    config = {**dotenv_values(root / ".env"), **dotenv_values(root / "doudian" / ".env"), **os.environ}
    loader = DoudianFeishuLoader(
        client=build_bitable_client(app_id=config.get("FEISHU_APP_ID"), app_secret=config.get("FEISHU_APP_SECRET")),
        app_token=config.get("DOUDIAN_FEISHU_APP_TOKEN"),
        product_table=config.get("DOUDIAN_FEISHU_PRODUCT_TABLE"),
        spec_table=config.get("DOUDIAN_FEISHU_SPEC_TABLE"),
    )
    product = build_task_params_from_queue_task(source, loader=loader)
    if not product.get("上架属性") or not product.get("规格模板_list"):
        raise ValueError("商品缺少上架属性或规格")
    return product


def _prepare_error(error):
    """检查包装异常的原始业务码，只对临时性错误做退避重试。"""
    for_error = error
    while for_error is not None:
        if isinstance(for_error, FeishuApiError):
            code = for_error.code
            if code is not None:
                return str(code) in {"1254290", "1255001", "1255002", "1255040"}, f"飞书查询失败（业务码 {code}）"
        if isinstance(for_error, exceptions.HTTPError) and for_error.response is not None:
            status = for_error.response.status_code
            return status == 429 or status >= 500, f"飞书查询失败（HTTP {status}）"
        if isinstance(for_error, (exceptions.ConnectionError, exceptions.Timeout)):
            return True, "飞书连接异常或超时"
        for_error = for_error.__cause__
    return False, f"飞书参数不完整或配置有误（{type(error).__name__}）"


def prepare_next(db_path):
    """一次只领取一个准备任务。网络查询在 SQLite 写事务之外执行。"""
    now = format_iso(utc_now())
    owner = token_hex(12)
    with session(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute(
            "SELECT 1 FROM dispatch_tasks WHERE job = ? AND status = ? AND leased_until > ?",
            (FEISHU_PREP_JOB, STATUS_RUNNING, now),
        ).fetchone()
        if active:
            return
        row = conn.execute(
            """SELECT task_id, payload_json FROM dispatch_tasks WHERE job = ?
               AND status IN (?, ?) AND (next_run_at IS NULL OR next_run_at <= ?)
               ORDER BY next_run_at, id LIMIT 1""",
            (FEISHU_PREP_JOB, STATUS_QUEUED, STATUS_PREP_RETRY, now),
        ).fetchone()
        if not row:
            return
        task_id = row["task_id"]
        payload = json.loads(row["payload_json"])
        payload["attempts"] += 1
        conn.execute(
            """UPDATE dispatch_tasks SET status = ?, consumer = ?, leased_until = ?,
               updated_at = ?, payload_json = ? WHERE task_id = ?""",
            (STATUS_RUNNING, owner, format_iso(utc_now() + timedelta(minutes=10)),
             now, json.dumps(payload, ensure_ascii=False), task_id),
        )
        started = store.get_dispatch_by_id(conn, task_id)
    publish_task_event(kind="task_updated", task=started)

    try:
        product = _load_product(payload["source"])
        retry, error = False, ""
    except Exception as exc:
        product = None
        retry, error = _prepare_error(exc)

    now = format_iso(utc_now())
    downstream = None
    with session(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        # 只有原领取者能提交结果，避免租约回收或取消后旧查询解锁下游。
        claim = conn.execute(
            "SELECT 1 FROM dispatch_tasks WHERE task_id = ? AND status = ? AND consumer = ?",
            (task_id, STATUS_RUNNING, owner),
        ).fetchone()
        if not claim:
            return
        config = payload.get("downstream")
        target = store.get_dispatch_by_id(conn, payload["downstream_task_id"]) if not config else None
        if not config and (not target or target["status"] != STATUS_WAIT_UPSTREAM):
            product, retry, error = None, False, "下游任务已移除或不再等待准备"
        if product is not None and config:
            # 生成下游与提交上游成功使用同一事务，重试不会留下重复的下游。
            body = dict(config["payload"])
            _apply_prepared_product(body, payload["source"], product, task_id)
            try:
                downstream = store.create_dispatch_task(conn, **{**config, "payload": body})
            except ValueError as exc:
                product, retry, error = None, False, f"下游任务配置无效：{exc}"
            else:
                payload["downstream_task_id"] = downstream["task_id"]
        elif product is not None:
            # 兼容变更前已经在等待上游的任务。
            body = target["payload"]
            _apply_prepared_product(body, payload["source"], product, task_id)
            scheduled = target.get("next_run_at") and target["next_run_at"] > now
            conn.execute(
                "UPDATE dispatch_tasks SET status = ?, payload_json = ?, updated_at = ? WHERE task_id = ?",
                (STATUS_SCHEDULED if scheduled else STATUS_QUEUED, json.dumps(body, ensure_ascii=False),
                 now, target["task_id"]),
            )
            downstream = store.get_dispatch_by_id(conn, target["task_id"])
        # 指数退避到五分钟上限，持续等待飞书恢复，但不占用上架设备。
        delay = min(300, 5 * 2 ** min(payload["attempts"] - 1, 6))
        conn.execute(
            """UPDATE dispatch_tasks SET status = ?, error = ?, next_run_at = ?,
               consumer = '', leased_until = NULL, updated_at = ?, payload_json = ? WHERE task_id = ?""",
            (STATUS_OK if product is not None else STATUS_PREP_RETRY if retry else STATUS_FAIL,
             error, format_iso(utc_now() + timedelta(seconds=delay)) if retry else None,
             now, json.dumps(payload, ensure_ascii=False), task_id),
        )
        finished = store.get_dispatch_by_id(conn, task_id)
    publish_task_event(kind="task_updated", task=finished)
    if downstream:
        publish_task_event(kind="task_created" if config else "task_updated", task=downstream)
