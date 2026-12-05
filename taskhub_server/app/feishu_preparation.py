# -*- coding: utf-8 -*-
"""抖店上架的飞书准备任务。网关后台查询，上架 Worker 只领取已准备的任务。"""

from __future__ import annotations

# json 保存任务参数，secrets 生成领取标识，datetime 计算租约和退避时间。
import json
from secrets import token_hex
from datetime import timedelta

# 旧版上游继续复用同一应用的查询代码，直到已经入队的历史任务处理完。
from apps.feishu.prepare_product import describe_prepare_error as _prepare_error
from apps.feishu.prepare_product import load_doudian_product as _load_product
from apps.feishu.prepare_product import JOB_NAME as PREPARE_PRODUCT_JOB

from . import store
from .db import (
    FEISHU_PREP_JOB, STATUS_FAIL, STATUS_OK, STATUS_PREP_RETRY, STATUS_QUEUED,
    STATUS_RUNNING, STATUS_SCHEDULED, STATUS_WAIT_UPSTREAM, session,
)
from .events import publish_task_event
from .schedule_util import format_iso, utc_now


def create_feishu_preparation(conn, *, platform: str = "doudian", **downstream):
    """将下游生成配置存入上游。查到完整商品前不创建下游任务。

    ``platform`` 决定准备任务按哪家平台解析飞书商品——``apps/feishu/prepare_product``
    里有 ``doudian`` 与 ``pdd`` 两条支路，取错会直接返回「该平台尚未配置飞书商品转换」。
    默认 ``doudian`` 与历史调用方保持一致。

    ``env_packages`` 让 Worker 侧加载对应业务包的 ``.env``（抖店 ``doudian``、
    拼多多 ``pdd``）。优先用下游应用配置里声明的包，缺省退回与平台同名，
    避免把拼多多任务丢给只装了抖店配置的执行机。
    """
    payload = downstream["payload"]
    previous = payload.get("channel_task")
    reference = dict(previous) if isinstance(previous, dict) else {}
    business = payload.get("task_param")
    business = business if isinstance(business, dict) else {}
    for key in ("record_id", "link_no", "channel", "shop"):
        value = payload.get(key) or business.get(key)
        if value:
            reference[key] = value
    schedule = {}
    if str(downstream.get("schedule_type") or "").strip().lower() in ("cron", "crontab"):
        # 飞书上游每轮重新查表，商品准备成功后立即创建该轮上架任务。
        schedule = {
            key: downstream[key] for key in (
                "schedule_type", "schedule_expr", "expires_at", "expire_in_sec", "expire_preset",
            ) if key in downstream
        }
        downstream.update(schedule_type="immediate", schedule_expr="")
    # 准备任务的 env 跟平台走；下游上架包仍写在 _downstream_config.task 里。
    env_packages = list(downstream.get("env_packages") or [])
    plat = (platform or "doudian").strip() or "doudian"
    if not env_packages:
        env_packages = [plat]
    if plat not in env_packages:
        env_packages = [plat] + env_packages
    # 天猫规格表常配在 doudian/.env（DOUDIAN_FEISHU_SPEC_TABLE），准备节点一并加载。
    if plat == "tmall" and "doudian" not in env_packages:
        env_packages.append("doudian")
    return store.create_dispatch_task(
        conn, job=PREPARE_PRODUCT_JOB, env_packages=list(env_packages), **schedule,
        priority=downstream.get("priority", 0),
        payload={
            "platform": plat,
            "source": reference,
            "_downstream_config": {
                "task": downstream,
                "result_key": "task_param",
                "target_key": "task_param",
            },
        },
    )


def _apply_prepared_product(body, source, product, upstream_id):
    """只写商品查询结果，保留下游配置的店铺、账号和设备。

    同时剔除 do_submit / force_republish：历史应用默认常误带试跑开关，
    正式上架下游缺省应正式提交（业务侧默认 do_submit=True）。
    """
    body["task_param"] = product
    body.pop("task_params", None)
    body.pop("do_submit", None)
    body.pop("force_republish", None)
    body["upstream_task_id"] = upstream_id
    body["prepared_upstream_task_id"] = upstream_id
    body["record_id"] = product.get("记录id") or source["record_id"]
    if product.get("链接编号"):
        body["link_no"] = product["链接编号"]
    if isinstance(body.get("channel_task"), dict):
        body["channel_task"]["record_id"] = body["record_id"]
        if body.get("link_no"):
            body["channel_task"]["link_no"] = body["link_no"]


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
