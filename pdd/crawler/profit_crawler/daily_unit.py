"""``pdd_daily_unit``：消费 TaskHub fanout 的单个 item，采集一个店铺的一种数据。

执行顺序固定为：校验 item → 飞书日志写「运行中」→ 复用 ``run_collection_job``
只采选定的 data_type 并落统一采集库 → 回写终态和店铺看板。状态日志写失败时
宁可让任务失败，也不产生调度系统看不见结果的静默采集。
"""

# datetime：严格校验统计日期格式。
from datetime import date
# typing：标准库类型标注；Callable 用于注入采集器与时钟。
from typing import Any, Callable, Dict, List, Mapping

from .daily_status import (
    DATA_TYPE_SCOPE,
    DATA_TYPE_JOB_SCOPE,
    STATUS_EMPTY,
    STATUS_FAILED,
    STATUS_SUCCESS,
    VALID_DATA_TYPES,
    DailyStatusBook,
    StatusWriteError,
    default_status_book,
    make_unit_key,
    now_ms,
    plain_text,
)
from .job import run_collection_job

JOB_NAME = "pdd_daily_unit"


def _fail_result(status: str, error: Any, **extra: Any) -> Dict[str, Any]:
    message = str(error)[:800]
    return {
        "ok": False,
        "job": JOB_NAME,
        "status": status,
        "error": message,
        "report": {"ok": False, "block": [message]},
        **extra,
    }


def _validate_item(payload: Dict[str, Any]) -> tuple[Dict[str, Any] | None, str]:
    """校验并规范化 fanout item；返回 (item, 错误信息)。"""

    raw = payload.get("item")
    if not isinstance(raw, Mapping):
        return None, "pdd_daily_unit 需要 TaskHub fanout 注入的 item 对象"
    run_id = plain_text(raw.get("run_id"))
    run_date = plain_text(raw.get("run_date"))
    shop_id = plain_text(raw.get("shop_id"))
    data_type = plain_text(raw.get("data_type"))
    if not run_id or not shop_id:
        return None, "item 缺少 run_id 或 shop_id"
    if data_type not in VALID_DATA_TYPES:
        return None, f"item 的 data_type 无效: {data_type or '<空>'}"
    try:
        parsed = date.fromisoformat(run_date)
    except ValueError:
        return None, f"item 的 run_date 不是有效 ISO 日期: {run_date or '<空>'}"
    if parsed.isoformat() != run_date:
        return None, f"item 的 run_date 必须使用 YYYY-MM-DD: {run_date}"
    unit_key = make_unit_key(run_id, shop_id, data_type)
    supplied_key = plain_text(raw.get("unit_key"))
    if supplied_key and supplied_key != unit_key:
        return None, "item 的 unit_key 与 run_id/shop_id/data_type 不一致"
    item = dict(raw)
    item.update({
        "unit_key": unit_key,
        "run_id": run_id,
        "run_date": run_date,
        "shop_id": shop_id,
        "shop_key": plain_text(raw.get("shop_key")) or shop_id,
        "data_type": data_type,
        "scope": DATA_TYPE_SCOPE[data_type],
    })
    return item, ""


def run_daily_unit(
    payload: Mapping[str, Any] | None,
    *,
    collector: Callable[[Dict[str, Any]], Dict[str, Any]] | None = None,
    status_book: Any | None = None,
    clock: Callable[[], int] | None = None,
) -> Dict[str, Any]:
    """执行一个单元；依赖均可注入，便于离线验证日志状态机与失败路径。"""

    data = dict(payload or {})
    item, error = _validate_item(data)
    if item is None:
        return _fail_result("invalid_payload", error)
    collector = collector or run_collection_job
    clock = clock or now_ms
    # 注入测试 book 时保留其时钟；生产 book 自己使用 now_ms。
    try:
        book = status_book or default_status_book()
    except Exception as exc:
        return _fail_result("status_start_failed", exc, unit_key=item["unit_key"], data_type=item["data_type"])
    warnings: List[str] = []
    try:
        begin_receipt = book.begin(item)
        if isinstance(begin_receipt, Mapping):
            warnings.extend(str(w) for w in begin_receipt.get("warnings", []) if str(w))
    except Exception as exc:
        return _fail_result(
            "status_start_failed",
            exc,
            unit_key=item["unit_key"],
            data_type=item["data_type"],
            run_id=item["run_id"],
            run_date=item["run_date"],
        )

    # 保留 TaskHub 外层上下文（shop_info、account_name、_worker_device_id 等），
    # 再用 item 的业务字段覆盖定位信息。scopes/data_types 强制限定为单类型。
    call_payload: Dict[str, Any] = {
        key: value for key, value in data.items()
        if key not in {"item", "item_index", "_split", "fanout"}
    }
    call_payload.update(item)
    call_payload.update({
        "run_id": item["run_id"],
        "business_date": item["run_date"],
        "shop_id": item["shop_id"],
        "scopes": [DATA_TYPE_JOB_SCOPE[item["data_type"]]],
        "data_types": [item["data_type"]],
    })
    # 外层 TaskHub 真实领取设备优先于配置表里的期望设备，供数据库审计使用。
    worker_device = plain_text(data.get("_worker_device_id"))
    if worker_device:
        call_payload["device_id"] = worker_device
    elif not plain_text(call_payload.get("device_id")):
        call_payload.pop("device_id", None)

    collector_result: Any = None
    try:
        collector_result = collector(call_payload)
    except Exception as exc:
        collector_result = _fail_result("collection_failed", exc)
    if not isinstance(collector_result, Mapping):
        collector_result = _fail_result("collection_failed", "采集器返回值不是对象")
    ok = bool(collector_result.get("ok"))
    try:
        record_count = max(0, int(collector_result.get("records") or 0)) if ok else 0
    except (TypeError, ValueError):
        ok = False
        record_count = 0
    batch_ids = collector_result.get("batch_ids") if isinstance(collector_result.get("batch_ids"), (list, tuple)) else []
    error_text = ""
    if not ok:
        error_text = plain_text(collector_result.get("error"))
        if not error_text:
            report = collector_result.get("report")
            blocks = report.get("block") if isinstance(report, Mapping) else None
            error_text = "；".join(str(part) for part in blocks) if isinstance(blocks, list) else str(collector_result.get("status") or "采集失败")

    try:
        finish_receipt = book.finish(
            item, ok=ok, record_count=record_count, batch_ids=batch_ids, error=error_text,
        )
        if isinstance(finish_receipt, Mapping):
            warnings.extend(str(w) for w in finish_receipt.get("warnings", []) if str(w))
    except Exception as exc:
        failed = _fail_result(
            "status_finish_failed", exc,
            unit_key=item["unit_key"], data_type=item["data_type"],
            run_id=item["run_id"], run_date=item["run_date"],
            records=record_count,
        )
        return failed

    final_status = STATUS_SUCCESS if ok and record_count > 0 else (STATUS_EMPTY if ok else STATUS_FAILED)
    result: Dict[str, Any] = dict(collector_result)
    result.update({
        "ok": ok,
        "job": JOB_NAME,
        "status": final_status,
        "unit_key": item["unit_key"],
        "run_id": item["run_id"],
        "run_date": item["run_date"],
        "shop_id": item["shop_id"],
        "data_type": item["data_type"],
        "scope": item["scope"],
        "records": record_count,
        "status_written": True,
    })
    if warnings:
        result["status_warnings"] = warnings
    if not ok:
        result.setdefault("error", error_text)
        result.setdefault("report", {"ok": False, "block": [error_text]})
    return result
