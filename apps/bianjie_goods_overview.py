# -*- coding: utf-8 -*-
"""边界 BI 商品总览每日全量采集任务。

调度名 ``bianjie_goods_overview``。默认采集北京时间昨日，也可传
``business_date=YYYY-MM-DD`` 补数；每次默认新建独立快照批次，``batch_id``
用于同一轮失败分片重试。流程为：接口核对 total → 官网异步导出 → 轮询
下载中心 → 下载并解析 XLSX → 通过统一采集库仓储写 collect_data。
登录态复用 ``bianjie/.bianjie_session.json``（从已登录浏览器导入，勿提交）。
"""

# datetime：计算北京时间昨日；timezone/timedelta 固定 UTC+8，避免依赖系统时区。
from datetime import date, datetime, timedelta, timezone
# os：读取 Session 路径、轮询参数与调度设备号；不读取或打印凭据内容。
import os
# typing：payload 类型。
from typing import Any

# get_logger：写运行日志；只记录业务日期、条数、任务/批次编号，不记录 Cookie/临时URL。
from common.runlog import get_logger
# 公共分层配置：根 .env 提供 MYSQL_*，bianjie/.env 提供 BIANJIE_SESSION_FILE。
from common.envload import load_envs
from .registry import register

JOB_NAME = "bianjie_goods_overview"


def _optional_text(value: Any) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _positive_env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    value = float(raw) if raw else default
    if value <= 0:
        raise ValueError(f"{name} 必须大于0")
    return value


def _business_date(payload: dict, *, now: datetime | None = None) -> str:
    """优先使用显式业务日；未指定时取北京时间昨日（当天报表尚未完整）。"""

    raw = _optional_text(payload.get("business_date"))
    if raw:
        # date.fromisoformat 只做格式校验；返回规范 ISO 字符串供数据库与接口共用。
        return date.fromisoformat(raw).isoformat()
    current = now or datetime.now(timezone(timedelta(hours=8)))
    return (current.astimezone(timezone(timedelta(hours=8))).date() - timedelta(days=1)).isoformat()


def _already_complete(batch: dict | None, day: str) -> bool:
    """同一 batch_id 已完成且来源/日期匹配时，原子重试直接返回旧回执。"""

    if not batch or batch.get("status") != "complete":
        return False
    from bianjie.collect.constants import DATA_TYPE, JOB_NAME as COLLECTOR_JOB, PLATFORM, SCOPE_KEY

    return bool(
        batch.get("job_name") == COLLECTOR_JOB
        and batch.get("platform") == PLATFORM
        and batch.get("data_type") == DATA_TYPE
        and batch.get("scope_key") == SCOPE_KEY
        and str(batch.get("start_date")) == day
        and str(batch.get("end_date")) == day
    )


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """执行一轮商品总览全量采集并落库，返回不含凭据的批次回执。"""

    load_envs("bianjie")
    # 延迟导入使 apps.registry 加载时只注册任务，不让调度进程启动就依赖所有采集库。
    from bianjie.client import BianjieClient
    from bianjie.collect.constants import DATA_TYPE, PLATFORM, SCOPE_KEY
    from bianjie.collect.export import (
        create_goods_overview_export,
        download_export_xlsx,
        fetch_goods_overview_total,
        list_export_tasks,
        wait_for_export_ready,
    )
    from bianjie.collect.parser import parse_goods_overview
    from bianjie.collect.repository import CollectionStore

    log = get_logger(JOB_NAME)
    day = _business_date(payload)
    batch_id = _optional_text(payload.get("batch_id"))
    if batch_id is not None:
        batch_id = batch_id.lower()
    task_id = _optional_text(payload.get("task_id") or payload.get("root_task_id"))
    run_id = _optional_text(payload.get("run_id"))
    device_id = _optional_text(payload.get("device_id") or os.getenv("DEVICE_ID"))

    # 先构造仓储，统一库未配置时在调用 BI 之前失败；不能把导出成功误报成已入库。
    store = CollectionStore()
    if batch_id is not None:
        existing = store.get_batch(batch_id)
        if _already_complete(existing, day):
            log.info("批次已完成，复用原回执: batch_id=%s rows=%s", batch_id, existing["actual_count"])
            return {
                "ok": True,
                "batch_id": batch_id,
                "business_date": day,
                "platform": PLATFORM,
                "data_type": DATA_TYPE,
                "scope_key": SCOPE_KEY,
                "count": int(existing["actual_count"]),
                "expected_count": int(existing["expected_count"]),
                "total_parts": int(existing["total_parts"]),
                "reused_complete": True,
                "export_task_id": None,
            }

    client = BianjieClient()
    session_path = (os.getenv("BIANJIE_SESSION_FILE") or "").strip() or None
    client.load_session(session_path)
    total = fetch_goods_overview_total(client, day)
    log.info("商品总览口径确认: date=%s total=%d", day, total)

    export_task_id = None
    if total == 0:
        # 明确零行本身是完整快照；无需请求官方导出，仓储仍会创建 complete 空批次。
        parsed = []
    else:
        previous = {str(task.get("id")) for task in list_export_tasks(client, day) if task.get("id") is not None}
        create_goods_overview_export(client, day, total, previous_ids=previous)
        task = wait_for_export_ready(
            client,
            day,
            previous_ids=previous,
            timeout_seconds=_positive_env_float("BIANJIE_GOODS_EXPORT_TIMEOUT_SECONDS", 900),
            poll_interval_seconds=_positive_env_float("BIANJIE_GOODS_EXPORT_POLL_SECONDS", 5),
        )
        export_task_id = str(task.get("id"))
        log.info("官方导出已就绪: date=%s task_id=%s", day, export_task_id)
        content = download_export_xlsx(client, task)
        # 解析后先验条数，再开数据库事务；任何表头/行数异常都不会产生 complete 批次。
        parsed = parse_goods_overview(content, expected_count=total)
        log.info("官方导出解析完成: date=%s rows=%d", day, len(parsed))

    chunk_size = int((os.getenv("BIANJIE_GOODS_CHUNK_SIZE") or "500").strip())
    saved = store.save_snapshot(
        parsed,
        business_date=day,
        batch_id=batch_id,
        chunk_size=chunk_size,
        task_id=task_id,
        device_id=device_id,
        run_id=run_id,
    )
    log.info(
        "商品总览快照入库完整: batch_id=%s date=%s rows=%d parts=%d",
        saved["batch_id"],
        day,
        saved["count"],
        saved["total_parts"],
    )
    return {
        "ok": True,
        "batch_id": saved["batch_id"],
        "business_date": day,
        "platform": PLATFORM,
        "data_type": DATA_TYPE,
        "scope_key": SCOPE_KEY,
        "count": saved["count"],
        "expected_count": total,
        "total_parts": saved["total_parts"],
        "reused_complete": saved["reused_complete"],
        "export_task_id": export_task_id,
    }


register(JOB_NAME, run)
