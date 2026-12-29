# -*- coding: utf-8 -*-
"""边界 BI 商品总览每日全量采集任务。

调度名 ``bianjie_goods_overview``。默认采集北京时间昨日，也可传
``business_date=YYYY-MM-DD`` 补数；每次默认新建独立快照批次，``batch_id``
用于同一轮失败分片重试。流程为：接口核对 total → 官网异步导出 → 轮询
下载中心 → 下载并解析 XLSX → 通过统一采集库仓储写 collect_data。
优先复用本地会话。缺少会话或明确过期时，使用任务绑定账号登录并保存会话，勿提交凭据。
"""

# datetime：计算北京时间昨日；timezone/timedelta 固定 UTC+8，避免依赖系统时区。
from datetime import date, datetime, timedelta, timezone
# os：读取 Session 路径、轮询参数与调度设备号；本地运行可读取业务配置，禁止输出凭据。
import os
# typing：payload 类型。
from typing import Any

# get_logger：写运行日志；只记录业务日期、条数、任务/批次编号，不记录 Cookie/临时URL。
from taskhub_core.runlog import get_logger
# 应用启动时从自己的 .env 加载 MYSQL_* 和 BIANJIE_SESSION_FILE。

JOB_NAME = "bianjie_goods_overview"


BEIJING_TZ = timezone(timedelta(hours=8))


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


def _collection_timing(batch: dict | None) -> dict[str, Any]:
    """从批次记录提取实际采集时间，供回执与来源统计日明确区分。

    ``collect_batches.finished_at`` 是公共仓储在完整快照提交时写入的真实时间；
    空快照没有 collect_data 行，也仍有批次完成时间。旧库或 SQLite 可能返回无时区
    的 DATETIME 或 ISO 文本，统一按北京时间解释并转成带 +08:00 的可读时间与毫秒值。
    已完成批次重试直接复用这里的原值，不会用当前重试时钟覆盖历史采集时间。
    """

    raw = (batch or {}).get("finished_at") or (batch or {}).get("started_at") or (batch or {}).get("created_at")
    if isinstance(raw, datetime):
        parsed = raw
    elif isinstance(raw, str) and raw.strip():
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    else:
        raise RuntimeError("完整采集批次缺少实际采集时间")
    parsed = parsed.replace(tzinfo=BEIJING_TZ) if parsed.tzinfo is None else parsed.astimezone(BEIJING_TZ)
    return {
        "data_date": str(batch.get("start_date") or ""),
        "collected_at": parsed.isoformat(timespec="milliseconds"),
        "collected_at_ms": int(parsed.timestamp() * 1000),
    }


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


def _taskhub_login_credentials(payload: dict[str, Any]) -> tuple[str, str] | None:
    """从 恩零``shop_info.accounts`` 选出本机可用的边界登录账号。

    Worker 领取任务时会把实际设备写入 ``_worker_device_id``；恩零的
    ``login_device_ids`` 表示允许在哪些 Worker 上使用该账号。这里的设备号
    用于选账号，不能拿来当边界 BI 登录表单的浏览器 deviceId。账号密码来自
    网关写入的任务信封，本函数只在内存中返回二元组，调用方不得记录其值。

    没有 ``shop_info``（本机 CLI 直接运行）时回退到 ``bianjie/.env`` 的
    ``BIANJIE_USERNAME`` / ``BIANJIE_PASSWORD``；缺少凭据则返回 None，
    继续走原有「读取本地 Session」路径。
    """

    shop_info = payload.get("shop_info")
    if not isinstance(shop_info, dict):
        username = _optional_text(os.getenv("BIANJIE_USERNAME"))
        password = os.getenv("BIANJIE_PASSWORD") or ""
        return (username, password) if username and password else None

    platform = _optional_text(shop_info.get("platform"))
    if platform and platform.upper() not in {"BI", "BIANJIE"}:
        raise RuntimeError("当前任务选择的不是边界BI账号分组，请核对店铺/账号配置")
    catalog = shop_info.get("accounts")
    if not isinstance(catalog, list) or not catalog:
        raise RuntimeError("恩零边界任务未注入账号配置，请确认任务绑定了边界BI账号分组")

    worker_id = _optional_text(
        payload.get("_worker_device_id") or payload.get("device_id") or os.getenv("DEVICE_ID")
    )
    wanted = _optional_text(payload.get("account_name") or payload.get("account") or payload.get("子账号"))
    eligible: list[dict[str, Any]] = []
    for item in catalog:
        if not isinstance(item, dict) or not item.get("enabled"):
            continue
        allowed = item.get("login_device_ids") or []
        if isinstance(allowed, str):
            allowed = [allowed]
        allowed_ids = {str(value).strip() for value in allowed if str(value).strip()}
        if allowed_ids and worker_id and worker_id not in allowed_ids:
            continue
        eligible.append(item)

    if wanted:
        matched = [item for item in eligible if _optional_text(item.get("account_name")) == wanted]
        if len(matched) != 1:
            raise RuntimeError("指定的边界BI账号未启用或未绑定到当前领取任务的设备")
        chosen = matched[0]
    elif len(eligible) == 1:
        chosen = eligible[0]
    elif not eligible:
        raise RuntimeError("恩零账号配置中没有可在当前设备使用的已启用边界BI账号")
    else:
        raise RuntimeError("恩零有多个可用边界BI账号，请在任务中明确指定 account_name")

    username = (
        _optional_text(chosen.get("account_name"))
        or _optional_text(chosen.get("login_id"))
        or _optional_text(chosen.get("phone"))
    )
    # 密码保持原样，不能 strip（前后空格也可能是合法密码的一部分）；空串视为未配置。
    password = chosen.get("password")
    password = password if isinstance(password, str) and password else ""
    if not username or not password:
        raise RuntimeError("恩零边界BI账号配置缺少登录账号或密码")
    return username, password


def _bianjie_login_device_id() -> str:
    """解析边界登录表单的浏览器 deviceId，复用项目已有的设备库能力。

    恩零的 Worker 设备名（例如 ``waai052``）决定「哪台机器可以领这个
    账号」；真正的 BI deviceId 则由 ``BIANJIE_DEVICE_ID`` 或
    ``bianjie/.bianjie_devices.json`` 提供。缺少时复用 ``ensure_device_id``
    自动采集并落本地设备库，避免把 Worker 名称误传成设备指纹。
    """

    from bianjie.device.collect import ensure_device_id
    from bianjie.device.store import DEFAULT_DEVICES_PATH, default_machine

    try:
        return ensure_device_id(
            explicit=os.getenv("BIANJIE_DEVICE_ID"),
            machine=os.getenv("BIANJIE_MACHINE", "").strip() or default_machine(),
            browser=os.getenv("BIANJIE_BROWSER", "chrome").strip() or "chrome",
            path=os.getenv("BIANJIE_DEVICES_FILE", "").strip() or str(DEFAULT_DEVICES_PATH),
            headless=True,
        )
    except Exception:  # noqa: BLE001 - 保留原异常链，任务入口给出可定位的错误
        raise RuntimeError("边界BI登录设备标识不可用，请检查本机设备配置") from None


def _login_and_save(client: Any, credentials: tuple[str, str], session_path: str | None) -> None:
    """用内存凭据登录并保存 Session；不输出用户名、密码、Cookie 或 token。"""

    username, password = credentials
    client.login(username, password, _bianjie_login_device_id())
    client.save_session(session_path)


def _load_or_login(
    client: Any,
    payload: dict[str, Any],
    session_path: str | None,
    log: Any,
) -> tuple[str, str] | None:
    """优先恢复本地 Session；缺失时用账号配置自动登录。返回内存凭据供失效重试。"""

    credentials = _taskhub_login_credentials(payload)
    try:
        client.load_session(session_path)
        return credentials
    except FileNotFoundError:
        if credentials is None:
            raise
    _login_and_save(client, credentials, session_path)
    log.info("边界BI本地会话缺失，已使用任务账号登录并保存会话")
    return credentials


def _is_auth_expired(exc: Exception) -> bool:
    """只把平台明确的登录失效业务码视为可刷新；风控与网络错误原样抛出。"""

    from bianjie.client import AUTH_EXPIRED_CODES

    text = str(exc)
    return any(f"code={code} " in text or text.endswith(f"code={code}") for code in AUTH_EXPIRED_CODES)


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """执行一轮商品总览全量采集并落库，返回不含凭据的批次回执。"""

    # 作为独立下游任务执行，采集成功不隐式写飞书，重试同步也不重复采集。
    if payload.get("operation") == "sync_bi_profit":
        from .src.bi_profit_sync import sync_bi_profit
        return sync_bi_profit(payload)
    # 延迟导入使 列出应用时只读取清单，不让调度进程启动就依赖所有采集库。
    from bianjie.client import BianjieClient
    from bianjie.collect.constants import DATA_TYPE, PLATFORM, SCOPE_KEY
    from bianjie.collect.export import (
        BianjieExportError,
        create_goods_overview_export,
        download_export_xlsx,
        fetch_goods_overview_total,
        list_export_tasks,
        wait_for_export_ready,
    )
    from applications.bianjie_goods_overview.src.parser import parse_goods_overview
    from applications.bianjie_goods_overview.src.repository import CollectionStore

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
                **_collection_timing(existing),
            }

    client = BianjieClient()
    session_path = (os.getenv("BIANJIE_SESSION_FILE") or "").strip() or None
    credentials = _load_or_login(client, payload, session_path, log)
    try:
        total = fetch_goods_overview_total(client, day)
    except BianjieExportError as exc:
        # BI 的登录失效常以 HTTP 200 + code=-1/-7/9901 返回；仅这些业务码用
        # 同一份内存凭据刷新一次。风控码、网络错误和其余异常不在这里重试。
        if credentials is None or not _is_auth_expired(exc):
            raise
        log.warning("边界BI登录态已失效，使用任务账号重新登录: batch_id=%s", batch_id or "-")
        _login_and_save(client, credentials, session_path)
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
        **_collection_timing(store.get_batch(saved["batch_id"])),
    }
