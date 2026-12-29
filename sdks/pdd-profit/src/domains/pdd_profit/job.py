"""``pdd_crawler`` 恩零 任务回调实现。

恩零 通过普通任务入口触发时，payload 只有运行时字段（``_worker_device_id``、
``run_device_id``）、店铺上下文（``shop_info`` / ``shop`` / ``销售店铺``）和
可选 ``scopes``，不会带手工调用时的 ``shop_id`` / ``business_date``。因此本模块
把 ``shop_info.shop_key``（没有时回退店铺名）作为稳定的采集范围标识，业务日期
默认取中国时区昨天（每日任务在次日采集上一自然日），让任务触发后直接进入真实采集。

登录复用 ``pdd.session`` 的账号解析与准备流程：
1. ``_task_session_account`` 按 恩零 店铺账号和设备绑定解析 Session 别名；
2. ``_login_credentials_from_shop`` 取该店铺的登录账号、密码、手机号；
3. ``_prepare_client`` 负责浏览器登录态、自动登录和短信接码；
4. 采集客户端打开 Cookie 实时回写，避免刷新后的登录态只留在内存。

完全不带业务意图的 payload（例如只有 ``_worker_device_id``）仍返回 ``idle``，
用于验证任务注册链路而不访问网络、不写数据库。
"""

# datetime：标准库，解析手工传入的 ISO 日期；默认昨日由 daily_plan 统一计算。
from datetime import date, datetime
# os：读取采集专用登录配置环境变量。
import os
# pathlib：判断和传递 Session 文件路径。
from pathlib import Path
# typing：标准库标注。
from typing import Any, Dict, List, Tuple

from pdd.client import PddClient

from taskhub_core.runlog import get_logger

from pdd.crawler.profit_crawler.models import DEFAULT_SCOPES, CollectionTask
from pdd.crawler.profit_crawler._report_date import default_report_date, _effective_report_date
from domains.pdd_profit.pipeline import ProfitPipeline
from domains.pdd_profit.repository import CollectionStore, SCHEMA_VERSIONS

JOB_NAME = "pdd_crawler"
# 恩零 普通任务一定会带店铺/账号上下文；只要出现这些键，就按真实触发处理，
# 不再要求前端额外填写手工调用的 shop_id 与 business_date。
TASKHUB_CONTEXT_KEYS = (
    "shop_info",
    "shop_key",
    "shop",
    "销售店铺",
    "销售渠道",
    "account_name",
    "子账号",
)
BUSINESS_KEYS = ("shop_id", "business_date", "scopes", "task_params", *TASKHUB_CONTEXT_KEYS)
SCOPE_DATA_TYPES = {
    "stable_cost": ("stable_cost_detail",),
    "whole_shop": ("whole_shop_summary", "whole_shop_detail"),
    "product": ("product_summary",),
}


def _as_bool(value: Any) -> bool:
    """把 恩零 可能传来的字符串布尔值按语义转换。"""

    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _report_date() -> date:
    """返回默认来源统计日（北京时间昨日）；固定 UTC+8，避免部署机时区导致错账。"""

    return default_report_date()


def _resolve_shop_id(data: Dict[str, Any], shop_info: Dict[str, Any]) -> str:
    """提取采集范围标识：手工 shop_id 优先，其次 恩零 稳定店铺键与展示名。"""

    for value in (
        data.get("shop_id"),
        shop_info.get("shop_key"),
        shop_info.get("shop_id"),
        shop_info.get("id"),
        data.get("shop_key"),
        data.get("shop"),
        data.get("销售店铺"),
        shop_info.get("name"),
    ):
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _normalise_scopes(value: Any) -> List[str]:
    """把界面传来的范围列表或逗号串整理成去重后的稳定顺序列表。

    界面可能把多选序列化成中文逗号串，重复范围也会让同一采集器执行两次并
    触发业务键重复；这里兼容中英文逗号并按首次出现顺序去重，保留调用方
    显式单范围语义，仅在所有项为空时才回落到默认三类范围。
    """

    if isinstance(value, str):
        raw_items = value.replace("，", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    elif value is None:
        raw_items = []
    else:
        raw_items = [value]
    scopes: List[str] = []
    for item in raw_items:
        text = str(item).strip()
        if text and text not in scopes:
            scopes.append(text)
    # 恩零 没有传范围时，默认同时采集稳定成本、全店托管和商品总成交；
    # 显式传入的范围（例如只跑 stable_cost）仍原样尊重，避免默认值改变手工任务的语义。
    return scopes or list(DEFAULT_SCOPES)


def _failure_message(error: Any) -> str:
    """提取任务失败原因，并附上接口 JSON 里可供下一步排障的错误字段。

    为什么需要：``PddApiError`` 对非 2xx 响应只把 ``HTTP 403 Forbidden`` 放在
    ``str(error)``，网关返回的 ``error_msg`` / ``error_code`` 留在 ``body``。
    Worker 只回传 ``report.block``，如果不在这里带出摘要，部署日志无法区分
    Origin/Referer 校验、权限不足还是其他网关拒绝。这里只取少量文本字段并截断，
    不记录 Cookie、Token、anti-content 或整份响应体。
    """

    message = str(error)
    body = getattr(error, "body", None)
    details: List[str] = []
    code = getattr(error, "code", None)
    if code is not None and str(code) not in message:
        details.append(f"code={str(code)[:40]}")
    if isinstance(body, dict):
        for key in ("error_msg", "errorMsg", "msg", "message", "error"):
            value = body.get(key)
            if value in (None, "") or isinstance(value, (dict, list)):
                continue
            text = str(value).replace("\r", " ").replace("\n", " ").strip()
            if text and text[:160] not in message and text[:160] not in details:
                details.append(f"{key}={text[:160]}")
    if details:
        message = f"{message} | {'; '.join(details[:4])}"
    return message[:800]


def _fail(status: str, error: Any, **extra: Any) -> Dict[str, Any]:
    """构造失败结果，同时把原因放进 ``report.block`` 供调度器回传网关。

    恩零 Worker 只用 ``report.block`` 拼接 ``last_error``；缺了它，任务页只会
    显示通用的 ``job ok=false``。同时写一条带步骤标记的日志，便于查看运行日志。
    """

    message = _failure_message(error)
    get_logger(JOB_NAME).warning("步骤:采集结束 status=%s error=%s", status, message)
    return {
        "ok": False,
        "job": JOB_NAME,
        "status": status,
        "error": message,
        "report": {"ok": False, "block": [message]},
        **extra,
    }


def _crawler_login(data: Dict[str, Any]) -> Tuple[Dict[str, Any] | None, PddClient | None]:
    """从共享会话库加载登录能力，离线的字段测试和计划任务不需要发布组件。"""
    from types import SimpleNamespace  # 用命名字段传递会话参数，沿用与上架相同的登录约定。
    from pdd.session.task_account import _login_credentials_from_shop, _task_session_account
    from pdd.session.prepare import _prepare_client
    from pdd.session.store import AccountStore
    from taskhub_core.defaults import resolve_cdp_url

    login = data.get("login") if isinstance(data.get("login"), dict) else {}
    shop_info = data.get("shop_info") if isinstance(data.get("shop_info"), dict) else {}

    # 第一步：恩零 账号 → 本机 Session 别名。pdd_publish 同款解析同时兼容
    # 主账号、子账号「店铺:角色」、显式 account/session_account 和多店设备绑定。
    alias = _task_session_account(data, shop_info)
    shop_account, shop_password, shop_phone = _login_credentials_from_shop(data, shop_info)

    # 第二步：登录凭据优先级。恩零 随任务下发的店铺账密优先，避免同一台机器
    # 采多家店时被全局环境变量带到别的店；手工 payload 的 login_* / 环境变量作为
    # 本地调试和旧调用的兼容入口保留。
    account = str(
        shop_account
        or data.get("login_account")
        or login.get("account")
        or os.getenv("PDD_CRAWLER_LOGIN_ACCOUNT")
        or os.getenv("PDD_LOGIN_ACCOUNT")
        or ""
    ).strip() or None
    password = str(
        shop_password
        or data.get("login_password")
        or login.get("password")
        or os.getenv("PDD_CRAWLER_LOGIN_PASSWORD")
        or os.getenv("PDD_LOGIN_PASSWORD")
        or ""
    ).strip() or None
    phone = str(
        shop_phone
        or data.get("login_phone")
        or login.get("phone")
        or data.get("phone")
        or os.getenv("PDD_LOGIN_PHONE")
        or ""
    ).strip() or None
    explicit_session = str(
        data.get("session_path")
        or login.get("session_path")
        or os.getenv("PDD_CRAWLER_SESSION_FILE")
        or ""
    ).strip()
    session_path = explicit_session
    if alias and not session_path:
        # 与共享会话库对齐：恩零 按账号别名定位专用 Session，
        # 兼容旧环境变量和手工 session_path；传给 _prepare_client 后由它负责登录/同步。
        session_path = str(AccountStore().path_for(alias))

    # 第三步：默认和 pdd_publish 一样允许自动登录/刷新；显式 auto_login=false
    # 时只复用现有 Session。手工 payload 若完全没有任何账号、凭据或 Session，
    # 不启动浏览器等待，直接交给任务入口返回 login_required。
    auto_login = _as_bool(data.get("auto_login", True))
    has_login_material = bool(
        alias
        or account
        or password
        or phone
        or (session_path and Path(session_path).is_file())
    )
    if not has_login_material:
        return None, None
    if not auto_login:
        # 显式关闭自动登录时，只允许复用已存在的 Session，不走浏览器。
        if not session_path or not Path(session_path).is_file():
            return None, None

    shop_name = str(
        shop_info.get("name")
        or data.get("shop")
        or data.get("销售店铺")
        or alias
        or account
        or ""
    ).strip()
    opts = SimpleNamespace(
        shop=shop_name or None,
        account=alias,
        cdp_url=resolve_cdp_url(data.get("cdp_url") or data.get("cdp")),
        session_path=session_path or None,
        auto_login=auto_login,
        login_account=account,
        login_password=password,
        login_phone=phone,
    )
    # _prepare_client 默认 auto_persist=False 是为了发布流程的兼容；采集是纯接口
    # 长流程，必须打开实时回写，把接口响应刷新出的 Cookie 保存回同一账号 Session。
    client = _prepare_client(opts, shop_name or alias or account or JOB_NAME)
    client.auto_persist = True
    mode = "auto" if auto_login else "session-only"
    get_logger(JOB_NAME).info(
        "步骤:登录就绪 mode=%s account=%s session=%s",
        mode,
        alias or account or "-",
        bool(session_path),
    )
    return {"mode": mode, "account": alias or account}, client


def _expected_groups(
    task: CollectionTask,
    data_types: Tuple[str, ...] | List[str] | None = None,
) -> List[Tuple[str, str, date]]:
    """列出每个启用范围应落库的完整快照身份，空结果也要生成空批次。"""

    groups: List[Tuple[str, str, date]] = []
    allowed = set(data_types) if data_types else None
    for scope in task.scopes:
        for data_type in SCOPE_DATA_TYPES.get(scope, ()):
            if allowed is not None and data_type not in allowed:
                continue
            identity = (data_type, task.shop_id, task.business_date)
            if identity not in groups:
                groups.append(identity)
    return groups


def run_collection_job(
    payload: Dict[str, Any], *, now: datetime | None = None
) -> Dict[str, Any]:
    """任务入口：空元数据空跑、dry-run 或真实采集并写统一采集库。"""

    data = dict(payload or {})
    if not any(key in data for key in BUSINESS_KEYS):
        return {
            "ok": True,
            "job": JOB_NAME,
            "status": "idle",
            "message": "任务已注册；未提供采集业务参数，本次为空跑，不访问网络、不写库。",
        }

    shop_info = data.get("shop_info") if isinstance(data.get("shop_info"), dict) else {}
    shop_id = _resolve_shop_id(data, shop_info)
    if not shop_id:
        return _fail(
            "invalid_payload",
            "采集任务缺少店铺标识：恩零 请在界面选择店铺并携带 shop_info.shop_key；"
            "手工调用请提供 shop_id。",
        )
    # 恩零 每日运行默认采昨日；显式补采可指定更早日期，但今天/未来统一
    # 收敛到昨日，避免旧任务快照重放时把尚未结束的今日数据当成日报。
    business_date_raw = str(data.get("business_date") or "").strip()
    latest_day = _report_date() if now is None else None

    try:
        business_date = _effective_report_date(
            business_date_raw or latest_day, latest=latest_day, now=now
        )
    except ValueError:
        return _fail("invalid_payload", f"business_date 不是有效 ISO 日期或格式不是 YYYY-MM-DD: {business_date_raw}")

    scopes = _normalise_scopes(data.get("scopes"))
    unknown = [item for item in scopes if item not in SCOPE_DATA_TYPES]
    if unknown:
        return _fail(
            "invalid_payload",
            f"未知采集范围: {unknown}；允许值: {sorted(SCOPE_DATA_TYPES)}",
        )
    # 可选的单数据类型白名单供每日单元复用同一采集/落库链路。只接受本任务
    # 已知类型，并且必须属于本次 scopes，避免请求写出一份与范围不符的快照。
    raw_data_types = data.get("data_types")
    selected_data_types: List[str] | None = None
    if raw_data_types is not None:
        if isinstance(raw_data_types, str):
            raw_data_types = [raw_data_types]
        if not isinstance(raw_data_types, (list, tuple, set)):
            return _fail("invalid_payload", "data_types 必须是数据类型数组")
        selected_data_types = [str(item).strip() for item in raw_data_types if str(item).strip()]
        known_types = {item for values in SCOPE_DATA_TYPES.values() for item in values}
        if not selected_data_types or any(item not in known_types for item in selected_data_types):
            return _fail("invalid_payload", f"data_types 无效: {selected_data_types}")
        allowed_for_scopes = {item for scope in scopes for item in SCOPE_DATA_TYPES[scope]}
        if any(item not in allowed_for_scopes for item in selected_data_types):
            return _fail("invalid_payload", "data_types 必须属于当前采集范围")
    dry_run = _as_bool(data.get("dry_run")) or _as_bool(data.get("dry-run"))
    options = data.get("collector_options") if isinstance(data.get("collector_options"), dict) else {}
    task = CollectionTask(
        shop_id=shop_id,
        business_date=business_date,
        scopes=scopes,
        dry_run=dry_run,
        mall_id=str(
            data.get("mall_id") or options.get("mall_id") or shop_info.get("mall_id") or ""
        ).strip(),
    )
    get_logger(JOB_NAME).info(
        "步骤:采集参数 shop_id=%s date=%s scopes=%s dry_run=%s account=%s",
        shop_id,
        business_date.isoformat(),
        scopes,
        dry_run,
        data.get("account_name") or data.get("account") or data.get("shop") or "-",
    )

    if dry_run:
        return {
            "ok": True,
            "job": JOB_NAME,
            "status": "dry_run",
            "shop_id": shop_id,
            "business_date": business_date.isoformat(),
            "scopes": scopes,
            "records": 0,
        }

    # 在访问网络前确认统一采集库配置存在；结果必须入库，不能只返回内存列表。
    try:
        store = CollectionStore()
    except Exception as exc:
        return _fail("config_error", exc)

    try:
        login_summary, client = _crawler_login(data)
    except Exception as exc:
        return _fail("login_failed", exc)
    if client is None:
        return _fail(
            "login_required",
            "未找到可用登录态：恩零 触发请选择绑定本机且启用登录凭据的店铺账号；"
            "手工调用请提供登录账号密码、有效 session_path，"
            "或设置 PDD_CRAWLER_LOGIN_ACCOUNT/PASSWORD。",
        )

    marketing_client = None
    try:
        # 真实 PddClient 的利润请求统一包裹为浏览器实时凭证适配器：营销域不认
        # mms 本地 anti 生成器；适配器按需附着 _crawler_login 已准备的 Chrome。
        # 离线测试的轻量替身没有 session/request，保留原调用路径与 ensure_anti。
        if callable(getattr(client, "request", None)) and hasattr(client, "session"):
            from taskhub_core.defaults import resolve_cdp_url
            from pdd.crawler.profit_crawler.marketing import BrowserMarketingClient

            marketing_client = BrowserMarketingClient(
                client,
                cdp_url=resolve_cdp_url(data.get("cdp_url") or data.get("cdp")),
            )
            pipeline_client = marketing_client
        else:
            ensure_anti = getattr(client, "ensure_anti", None)
            if callable(ensure_anti):
                ensure_anti()
            pipeline_client = client
        product_endpoint = str(data.get("product_endpoint") or options.get("product_endpoint") or "").strip() or None
        pipeline = ProfitPipeline(client=pipeline_client, product_endpoint=product_endpoint)
        # 保持原调用签名，兼容已有测试替身和外部仅实现 collect(task) 的采集管线。
        if selected_data_types is None:
            records = pipeline.collect(task)
        else:
            records = pipeline.collect(task, data_types=selected_data_types)
    except NotImplementedError as exc:
        return _fail("not_implemented", exc)
    except Exception as exc:
        return _fail("collection_failed", exc)
    finally:
        if marketing_client is not None:
            marketing_client.close()

    # 按数据类型分组；某个范围返回空结果时也要写入完整空快照。
    grouped: Dict[Tuple[str, str, date], List[Any]] = {
        identity: [] for identity in _expected_groups(task, selected_data_types)
    }
    for record in records:
        identity = (record.data_type, record.scope_key, record.business_date)
        grouped.setdefault(identity, []).append(record)
    batches: List[Dict[str, Any]] = []
    try:
        for (data_type, scope_key, day), group_records in grouped.items():
            record_versions = {int(record.schema_version) for record in group_records}
            if len(record_versions) > 1:
                raise ValueError(f"{data_type} 同批次记录 schema_version 不一致")
            # 有记录用记录版本；完整空快照用该类型当前最新版本（商品数据为 v2），
            # 由 repository 再次校验版本和结构，避免把新结构登记成旧 v1。
            schema_version = (
                record_versions.pop()
                if record_versions
                else max(SCHEMA_VERSIONS[data_type])
            )
            result = store.save_snapshot(
                group_records,
                data_type=data_type,
                scope_key=scope_key,
                business_date=day,
                task_id=str(data.get("task_id") or data.get("_task_id") or "").strip() or None,
                device_id=str(data.get("_worker_device_id") or data.get("device_id") or "").strip() or None,
                run_id=str(data.get("run_id") or "").strip() or None,
                job_name=JOB_NAME,
                schema_version=schema_version,
            )
            batches.append({"data_type": data_type, "scope_key": scope_key, **result})
    except Exception as exc:
        return _fail("persist_failed", exc)

    get_logger(JOB_NAME).info(
        "步骤:采集完成 shop_id=%s records=%s batches=%s",
        shop_id,
        len(records),
        len(batches),
    )
    return {
        "ok": True,
        "job": JOB_NAME,
        "status": "complete",
        "shop_id": shop_id,
        "business_date": business_date.isoformat(),
        "scopes": scopes,
        "records": len(records),
        "batches": batches,
        "batch_ids": [item["batch_id"] for item in batches],
        "login": login_summary or {"mode": "session-only"},
    }
