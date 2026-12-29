"""拼多多每日采集结果 → 飞书四张业务表（独立下游同步）。

本模块只读统一采集库的 ``collect_latest``（完整快照），不调用拼多多，也不修改采集
批次。同步账本复用公共表 ``collect_sync_records``：每次外部写前先提交 ``sending``，
成功后记 ``synced``；回执不明记 ``unknown``，下次先列出飞书实际记录再决定更新或新增。
删除也走同样的“先占位、后回查”流程，从而覆盖完整空快照，同时避免盲目重复新增。

唯一键由飞书只读公式计算。现网公式使用数据日期、**店铺名称**和商品 ID，因此同步
先按公式结果定位已有行；若同一公式命中别的店铺 ID 或数据日期，立即报冲突，绝不覆盖
其它店铺的数据。飞书 API 与 MySQL 驱动均复用公共封装，本模块不新增公共 API。
"""

from __future__ import annotations

import hashlib  # 生成事务级命名锁，防止公式键或店铺范围被并发同步。
import json  # 将扩展指标保存为可读 JSON 文本字段。
import os  # 读取统一库名、飞书应用与目标表配置。
import uuid  # 自动运行缺少编号时生成本次任务追踪标识。
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, Mapping, Optional

from taskhub_feishu.bitable import BitableClient  # 公共飞书多维表客户端，复用其分页与错误解析。
from taskhub_db import MysqlClient  # 公共 MySQL 连接，不另建驱动或连接池。
from taskhub_core.runlog import get_logger  # 应用日志，失败只记录异常摘要且不输出凭据。

from domains.pdd_profit.daily_status import DEFAULT_APP_TOKEN, DEFAULT_CONFIG_TABLE_ID, date_to_ms, plain_text

PLATFORM = "pdd"
JOB_NAME = "pdd_daily_feishu_sync"
TABLE_IDS: Dict[str, str] = {
    "stable_cost_detail": "tblTqd3kECaWop4W",
    "whole_shop_summary": "tbl02Ydnj7HBZltB",
    "whole_shop_detail": "tblKJkSX1fmZbtNR",
    "product_summary": "tbltx3cmnZAClzsH",
}
DATA_TYPES = tuple(TABLE_IDS)
REPORT_TIMEZONE = timezone(timedelta(hours=8))


class SyncError(RuntimeError):
    """可映射到任务结果错误码的同步失败。"""

    def __init__(self, code: str, message: Any) -> None:
        super().__init__(str(message))
        self.code = code


@dataclass(frozen=True)
class SyncRequest:
    shop_id: str
    business_date: str
    data_types: tuple[str, ...]
    shop_name: str
    task_id: str
    shop_name_from_payload: bool


@dataclass
class DesiredRow:
    data_type: str
    data_id: int
    batch_id: str
    source_hash: bytes
    key_hash: bytes
    logical_key: str
    fields: Dict[str, Any]
    display_task_id: str
    collected_at_ms: int


def _hash(value: Any) -> bytes:
    """与公共采集仓储一致的 SHA-256；这里只把数据库的 BINARY(32) 统一成 bytes。"""
    if isinstance(value, str):
        return bytes.fromhex(value)
    return bytes(value)


def _collected_at_ms(value: Any) -> int:
    """把 ``collect_latest.collected_at`` 转成飞书毫秒字段，拒绝用同步时钟替代。

    真实 MySQL 的 DATETIME 经 PyMySQL 返回不带时区的 ``datetime``，其值来自数据库
    会话的北京时间；旧数据或 SQLite 可能返回 ISO 文本。统一按 UTC+8 解释无时区值，
    带时区值先换算到北京时间；省略时区不能误当成 UTC，否则采集时间会少八小时。
    """

    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        parsed = None
        numeric = int(value)
        # 测试替身可能直接存毫秒；小于 10^11 的正数按秒解释。
        if numeric > 0:
            return numeric if numeric >= 100_000_000_000 else numeric * 1000
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("collected_at 不是有效时间") from exc
    else:
        raise ValueError("collected_at 为空")
    if parsed is None:
        raise ValueError("collected_at 不是有效时间")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=REPORT_TIMEZONE)
    else:
        parsed = parsed.astimezone(REPORT_TIMEZONE)
    return int(parsed.timestamp() * 1000)


def _utf8_len(value: Any, limit: int = 500) -> str:
    """错误摘要只保留有限 UTF-8 字节，避免把整段响应写进账本或日志。"""
    text = str(value)
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def _number(value: Any, field: str, *, count: bool = False, percent: bool = False) -> Any:
    """把采集层的十进制原值转换成飞书数字字段可接受的值。

    采集层保留平台原样字符串（如 ``"1,234"``、``"12.35%"``），不能直接交给飞书
    数字列。这里只做显示格式到数值的确定性换算，不修正平台数值、不做四舍五入。
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} 不是有效数值")
    text = str(value).strip() if not isinstance(value, (int, float, Decimal)) else value
    if isinstance(text, str):
        text = text.replace(",", "")
        if percent and text.endswith("%"):
            text = text[:-1].strip()
    try:
        number = Decimal(str(text))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} 不是有效数值: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"{field} 不是有限数值")
    if count:
        if number != number.to_integral_value():
            raise ValueError(f"{field} 应为整数: {value!r}")
        return int(number)
    return int(number) if number == number.to_integral_value() else float(number)


def _json(value: Any) -> str:
    """生成稳定、可读的 JSON 文本；NaN 等非法值直接让同步在写前失败。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _stored_object(value: Any) -> Optional[Mapping[str, Any]]:
    """把驱动返回的 JSON 文本还原为对象，错误形态交给调用方决定如何隔离。

    仓储层通过 ``json.loads`` 解码 ``collect_data.data``，但本模块独立下游直接用
    SQL 读取 ``collect_latest``，PyMySQL 对 MySQL JSON 列返回的仍是字符串。内存
    替身和部分驱动可能直接给对象，因此两种形态都要接受；不能假设真实库等于测试
    替身的返回类型。这里不修改源值，解析失败返回 None，由字段校验统一报错。
    """
    if isinstance(value, Mapping):
        return value
    if isinstance(value, (str, bytes, bytearray)):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError, UnicodeDecodeError):
            return None
        return decoded if isinstance(decoded, Mapping) else None
    return None


def _validate_request(payload: Mapping[str, Any]) -> SyncRequest:
    if not isinstance(payload, Mapping):
        raise SyncError("invalid_payload", "同步入参必须是 JSON 对象")
    shop_id = str(payload.get("shop_id") or "").strip()
    if not shop_id:
        raise SyncError("invalid_payload", "缺少 shop_id")
    raw_day = str(payload.get("run_date") or payload.get("business_date") or "").strip()
    try:
        day = date.fromisoformat(raw_day)
    except ValueError as exc:
        raise SyncError("invalid_payload", "run_date/business_date 必须为 YYYY-MM-DD") from exc
    if day.isoformat() != raw_day:
        raise SyncError("invalid_payload", "run_date/business_date 必须为 YYYY-MM-DD")
    raw_types = payload.get("data_types")
    if raw_types is None:
        types = DATA_TYPES
    else:
        if isinstance(raw_types, str):
            raw_types = [raw_types]
        if not isinstance(raw_types, (list, tuple)):
            raise SyncError("invalid_payload", "data_types 必须是数据类型数组")
        # 去重但保持调用方顺序，结果与调试更直观。
        types = tuple(dict.fromkeys(str(item).strip() for item in raw_types if str(item).strip()))
        if not types or any(item not in TABLE_IDS for item in types):
            raise SyncError("invalid_payload", f"data_types 允许值: {list(DATA_TYPES)}")
    raw_name = payload.get("shop_name")
    shop_name = str(raw_name).strip() if raw_name is not None else ""
    task_id = str(payload.get("task_id") or payload.get("_task_id") or payload.get("run_id") or "").strip()
    return SyncRequest(shop_id, raw_day, types, shop_name, task_id, bool(shop_name))


def _plan_status(raw_plan: Any) -> str:
    """只写平台明确返回的文本状态，不把未知整数状态码翻译成猜测的业务含义。"""
    if not isinstance(raw_plan, Mapping):
        return ""
    for key in ("planStatusDesc", "statusDesc", "planStatusName", "statusName", "planStatusText"):
        value = plain_text(raw_plan.get(key))
        if value:
            return value
    return ""


def _common_detail_fields(
    data: Mapping[str, Any], *, day: str, shop_id: str, shop_name: str, display_task_id: str, now_ms: int
) -> Dict[str, Any]:
    metrics = data.get("metrics") if isinstance(data.get("metrics"), Mapping) else {}
    return {
        "数据日期": date_to_ms(day),
        "店铺ID": shop_id,
        "店铺名称": shop_name,
        "商品ID": str(data.get("goods_id") or ""),
        "商品名称": str(data.get("goods_name") or ""),
        "广告ID": str(data.get("ad_id") or ""),
        "推广计划ID": str(data.get("plan_id") or ""),
        "推广分组": str(data.get("ad_group_name") or data.get("ad_group_id") or ""),
        "推广状态": str(data.get("promotion_status") or ""),
        "日预算限额": _number(data.get("daily_budget"), "daily_budget"),
        "ROI目标值": _number(data.get("target_roi"), "target_roi"),
        "推广花费": _number(data.get("spend"), "spend"),
        "净交易额": _number(data.get("net_gmv"), "net_gmv"),
        "净实际投产比": _number(data.get("actual_roi"), "actual_roi"),
        "净成交笔数": _number(data.get("net_orders"), "net_orders", count=True),
        "曝光量": _number(metrics.get("impression"), "impression", count=True),
        "点击量": _number(metrics.get("click"), "click", count=True),
        "点击率": _number(metrics.get("ctr"), "ctr", percent=True),
        "成交笔数": _number(metrics.get("orderNum"), "orderNum", count=True),
        "点击转化率": _number(metrics.get("cvr"), "cvr", percent=True),
        "总营销花费": _number(metrics.get("marketingSpend"), "marketingSpend"),
        "交易额": _number(metrics.get("gmv"), "gmv"),
        "扩展指标JSON": _json(dict(metrics)),
        "任务ID": display_task_id,
        "采集时间": now_ms,
    }


def _summary_fields(
    data: Mapping[str, Any], *, day: str, shop_id: str, shop_name: str, display_task_id: str, now_ms: int
) -> Dict[str, Any]:
    metrics = data.get("metrics") if isinstance(data.get("metrics"), Mapping) else {}
    return {
        "数据日期": date_to_ms(day),
        "店铺ID": shop_id,
        "店铺名称": shop_name,
        "mall_id": str(data.get("mall_id") or ""),
        "计划ID": str(data.get("plan_id") or ""),
        "计划状态": _plan_status(data.get("raw_plan")),
        "总预算日限额": _number(data.get("daily_budget"), "daily_budget"),
        "总净目标投产比": _number(data.get("target_roi"), "target_roi"),
        "花费": _number(data.get("spend"), "spend"),
        "净交易额": _number(data.get("net_gmv"), "net_gmv"),
        "净实际投产比": _number(data.get("actual_roi"), "actual_roi"),
        "净成交笔数": _number(data.get("net_orders"), "net_orders", count=True),
        "曝光量": _number(metrics.get("impression"), "impression", count=True),
        "点击量": _number(metrics.get("click"), "click", count=True),
        "点击率": _number(metrics.get("ctr"), "ctr", percent=True),
        "成交笔数": _number(metrics.get("orderNum"), "orderNum", count=True),
        "点击转化率": _number(metrics.get("cvr"), "cvr", percent=True),
        "总营销花费": _number(metrics.get("marketingSpend"), "marketingSpend"),
        "交易额": _number(metrics.get("gmv"), "gmv"),
        "扩展指标JSON": _json(dict(metrics)),
        "任务ID": display_task_id,
        "采集时间": now_ms,
    }


def _product_fields(
    data: Mapping[str, Any], *, day: str, shop_id: str, shop_name: str, display_task_id: str, now_ms: int
) -> Dict[str, Any]:
    decoded = data.get("decoded_fields") if isinstance(data.get("decoded_fields"), Mapping) else {}
    raw = data.get("raw") if isinstance(data.get("raw"), Mapping) else {}
    pv = data.get("goods_pv")
    if pv in (None, ""):
        pv = decoded.get("goodsPv")
    return {
        "数据日期": date_to_ms(day),
        "店铺ID": shop_id,
        "店铺名称": shop_name,
        "商品ID": str(data.get("goods_id") or ""),
        "商品名称": str(data.get("goods_name") or ""),
        "新增商品访客数": _number(data.get("new_goods_visitors"), "new_goods_visitors", count=True),
        "成交转化率": _number(data.get("conversion_rate"), "conversion_rate", percent=True),
        "商品浏览量": _number(pv, "goods_pv", count=True),
        "成交买家数": _number(decoded.get("payOrdrUsrCnt"), "payOrdrUsrCnt", count=True),
        "成交订单数": _number(decoded.get("payOrdrCnt"), "payOrdrCnt", count=True),
        "原始字段JSON": _json(dict(raw)),
        "解码字段JSON": _json(dict(decoded)),
        "任务ID": display_task_id,
        "采集时间": now_ms,
    }


def desired_row(
    data_type: str, row: Mapping[str, Any], *, day: str, shop_id: str, shop_name: str,
    sync_task_id: str, collected_at_ms: int | None = None,
) -> DesiredRow:
    """严格校验单条采集快照并生成飞书字段；所有转换在首次写飞书之前发生。"""
    # 真实 SQL 查询拿到的是 JSON 文本；先解码再校验，避免把正常快照误判成坏数据。
    data = _stored_object(row.get("data"))
    if data is None:
        raise SyncError("invalid_snapshot", f"{data_type} 快照 data 不是对象")
    actual_shop = str(data.get("shop_id") or "").strip()
    if actual_shop != shop_id:
        raise SyncError("scope_mismatch", f"{data_type} 数据店铺与采集范围不一致")
    goods_id = str(data.get("goods_id") or "").strip()
    if data_type == "whole_shop_summary":
        logical_key = f"{day}_{shop_name}"
    else:
        if not goods_id:
            raise SyncError("invalid_snapshot", f"{data_type} 商品 ID 为空，无法生成唯一键")
        logical_key = f"{day}_{shop_name}_{goods_id}"
    source_hash = _hash(row["data_hash"])
    key_hash = _hash(row["business_key_hash"])
    display_task_id = str(row.get("task_id") or sync_task_id)[:128]
    try:
        actual_collected_at = collected_at_ms if collected_at_ms is not None else _collected_at_ms(row.get("collected_at"))
    except ValueError as exc:
        raise SyncError("invalid_snapshot", f"{data_type} 快照缺少有效实际采集时间: {exc}") from exc
    common = {
        "day": day, "shop_id": shop_id, "shop_name": shop_name,
        "display_task_id": display_task_id, "now_ms": actual_collected_at,
    }
    try:
        if data_type == "whole_shop_summary":
            fields = _summary_fields(data, **common)
        elif data_type in ("stable_cost_detail", "whole_shop_detail"):
            fields = _common_detail_fields(data, **common)
        elif data_type == "product_summary":
            fields = _product_fields(data, **common)
        else:
            raise SyncError("invalid_payload", f"未知数据类型 {data_type}")
    except (ValueError, TypeError) as exc:
        raise SyncError("mapping_failed", f"{data_type} 字段转换失败: {exc}") from exc
    return DesiredRow(
        data_type, int(row["id"]), str(row["batch_id"]), source_hash, key_hash,
        logical_key, fields, display_task_id, actual_collected_at,
    )


class FeishuDailySync:
    """一次运行一个店铺、一个日期、一个或多个业务表。

    ``db`` 可使用真实 ``MysqlClient``，测试可注入同形连接上下文；``client`` 同公共
    ``BitableClient`` 的四个方法（list/create/update/delete）。时间与追踪编号可注入，
    让测试断言稳定。运行期间持有 MySQL GET_LOCK，避免双进程同时创建同一公式键。
    """

    def __init__(
        self, *, db: Any, client: Any, app_token: str = DEFAULT_APP_TOKEN,
        config_table_id: str = DEFAULT_CONFIG_TABLE_ID,
        clock_ms: Optional[Callable[[], int]] = None,
    ) -> None:
        self.db = db
        self.client = client
        self.app_token = app_token
        self.config_table_id = config_table_id
        # 兼容旧构造参数；飞书采集时间必须来自源快照 collected_at，参数不再参与写入。
        self.clock_ms = clock_ms

    def _shop_name(self, request: SyncRequest) -> str:
        if request.shop_name:
            return request.shop_name
        rows = self.client.list_records(self.app_token, self.config_table_id, page_size=100, max_pages=None)
        matches = [r for r in rows if plain_text((r.get("fields") or {}).get("店铺ID")) == request.shop_id]
        names = {plain_text((r.get("fields") or {}).get("店铺名称")) for r in matches}
        names.discard("")
        if len(names) != 1:
            raise SyncError("shop_name_unavailable", f"配置表无法唯一确定店铺名称: shop_id={request.shop_id}, 候选数={len(names)}")
        return names.pop()

    @staticmethod
    def _lock_names(request: SyncRequest, shop_name: str) -> tuple[str, ...]:
        """返回本次同步必须同时持有的命名锁，始终按名称排序以避免互相等待。

        飞书公式用「日期 + 店铺名称」区分行，所以不同 ``shop_id`` 配置同名店铺时
        必须共享一把公式命名空间锁；而删除审计按 ``shop_id + 日期`` 判断旧行，
        所以同一店铺即使换了名称也必须共享一把范围锁。两把锁分别覆盖这两个
        真实冲突域，只锁其中一个仍会让另一维度并发穿透。
        """
        day = request.business_date
        namespace = f"pdd_fs_name:{shop_name}:{day}".encode("utf-8")
        scope = f"pdd_fs_scope:{request.shop_id}:{day}".encode("utf-8")
        names = (
            "pdd_fs_n_" + hashlib.sha256(namespace).hexdigest()[:48],
            "pdd_fs_s_" + hashlib.sha256(scope).hexdigest()[:48],
        )
        return tuple(sorted(names))

    def run(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        """执行并返回结构化结果；调度和单元测试都无需依赖异常控制流程。"""
        try:
            return self._run(payload)
        except SyncError as exc:
            return {"ok": False, "job": JOB_NAME, "status": "failed", "error_code": exc.code, "error": _utf8_len(exc)}
        except Exception as exc:  # noqa: BLE001 - 连接/飞书等外部失败统一收敛为任务失败
            return {"ok": False, "job": JOB_NAME, "status": "failed", "error_code": "sync_failed", "error": _utf8_len(exc)}

    def _run(self, payload: Mapping[str, Any]) -> Dict[str, Any]:
        request = _validate_request(payload)
        run_token = ("pdd_feishu_sync:" + (request.task_id or uuid.uuid4().hex))[:128]
        with self.db.connection() as (conn, cur):
            # 店铺名称解析只读飞书配置表，可在持有写锁前完成；拿到真实名称后
            # 同时申请公式命名空间锁和店铺范围锁，两把都拿到才允许写飞书。
            shop_name = self._shop_name(request)
            held_locks = []
            try:
                for lock in self._lock_names(request, shop_name):
                    cur.execute("SELECT GET_LOCK(%s, 0) AS acquired", (lock,))
                    if not (cur.fetchone() or {}).get("acquired"):
                        raise SyncError("sync_in_progress", "同一店铺或店铺名称和日期已有同步任务在运行")
                    held_locks.append(lock)
                results = {}
                for data_type in request.data_types:
                    results[data_type] = self._sync_table(conn, cur, request, shop_name, data_type, run_token)
                return {
                    "ok": True, "job": JOB_NAME, "status": "ok", "shop_id": request.shop_id,
                    "business_date": request.business_date, "tables": results,
                }
            finally:
                # 只释放本连接已经拿到的锁；任一释放失败也要继续尝试其余锁。
                for lock in reversed(held_locks):
                    try:
                        cur.execute("SELECT RELEASE_LOCK(%s)", (lock,))
                    except Exception:
                        get_logger(JOB_NAME).warning("步骤:释放同步锁失败 lock=%s", lock)

    def _sync_table(
        self, conn: Any, cur: Any, request: SyncRequest, shop_name: str, data_type: str, run_token: str,
    ) -> Dict[str, Any]:
        table_id = TABLE_IDS[data_type]
        day = request.business_date
        cur.execute(
            "SELECT batch_id FROM collect_batches WHERE platform=%s AND data_type=%s AND scope_key=%s "
            "AND collect_mode='snapshot' AND status='complete' AND start_date<=%s AND end_date>=%s "
            "ORDER BY id DESC LIMIT 1",
            (PLATFORM, data_type, request.shop_id, day, day),
        )
        batch = cur.fetchone()
        if not batch:
            raise SyncError("missing_snapshot", f"{data_type} 没有覆盖 {day} 的完整采集批次")
        batch_id = str(batch["batch_id"])
        cur.execute(
            "SELECT id,batch_id,task_id,data,data_hash,business_key_hash,collected_at FROM collect_latest "
            "WHERE platform=%s AND data_type=%s AND scope_key=%s AND business_date=%s ORDER BY id",
            (PLATFORM, data_type, request.shop_id, day),
        )
        rows = list(cur.fetchall())
        if any(str(row["batch_id"]) != batch_id for row in rows):
            raise SyncError("snapshot_inconsistent", f"{data_type} 读取到的快照并非来自最新完整批次")
        desired_rows = [
            desired_row(data_type, row, day=day, shop_id=request.shop_id, shop_name=shop_name,
                        sync_task_id=run_token)
            for row in rows
        ]
        by_key: Dict[str, DesiredRow] = {}
        for item in desired_rows:
            if item.logical_key in by_key:
                raise SyncError("duplicate_logical_key", f"{data_type} 同一公式唯一键出现多条记录")
            by_key[item.logical_key] = item

        items = self.client.list_records(self.app_token, table_id, page_size=100, max_pages=None)
        existing: Dict[str, Dict[str, Any]] = {}
        for record in items:
            fields = record.get("fields") or {}
            key = plain_text(fields.get("唯一键"))
            if not key:
                continue
            if key in existing:
                # 公式键理论上唯一；若外部已有重复，直接停止，避免把错误扩散到账本。
                raise SyncError("target_duplicate", f"{data_type} 飞书返回重复公式键")
            existing[key] = record
        for key in by_key:
            record = existing.get(key)
            if record is not None:
                fields = record.get("fields") or {}
                if plain_text(fields.get("店铺ID")) != request.shop_id or int(fields.get("数据日期") or 0) != date_to_ms(day):
                    raise SyncError("target_conflict", f"{data_type} 公式唯一键已被其它店铺或日期占用")

        ledger = self._scope_ledger(cur, data_type, table_id, request.shop_id, day)
        counters = {"created": 0, "updated": 0, "unchanged": 0, "deleted": 0, "empty": not desired_rows}

        # 在首次外部写入前先审计所有待删行。若目标表混入非本任务创建的记录，整次失败，
        # 避免出现“前半部分已新增、后半部分才发现不能删”的半完成状态。
        stale_targets = []
        active_states = ("synced", "sending", "unknown", "deleting")
        for key, record in existing.items():
            if key in by_key:
                continue
            fields = record.get("fields") or {}
            if plain_text(fields.get("店铺ID")) != request.shop_id or int(fields.get("数据日期") or 0) != date_to_ms(day):
                continue
            rid = str(record["record_id"])
            entry = next((e for e in ledger.values() if e.get("target_record_id") == rid), None)
            if entry is None:
                # 新增请求已发出但回执丢失时，账本里的 record_id 仍为空。用上次发送的
                # 商品 ID 与该行现有公式键对应，仍可确认这条外部记录确由本任务创建。
                for candidate in ledger.values():
                    if candidate.get("target_record_id") or candidate.get("status") not in active_states:
                        continue
                    # 占位记录关联的发送内容也来自 JSON 列；真实驱动返回文本，必须先解码，
                    # 否则新增回执丢失后的清理无法识别该飞书行，只能误报 unmanaged_target_row。
                    sent = _stored_object(candidate.get("sent_data"))
                    if sent is None:
                        continue
                    expected = f"{day}_{plain_text(fields.get('店铺名称'))}"
                    if data_type != "whole_shop_summary":
                        expected += "_" + str(sent.get("goods_id") or "")
                    if key == expected:
                        entry = candidate
                        break
            if entry is None or entry["status"] not in active_states:
                raise SyncError("unmanaged_target_row", f"{data_type} 目标表存在非本任务管理的同店同日期行: {rid}")
            stale_targets.append((key, rid, entry))

        for item in desired_rows:
            rec = existing.get(item.logical_key)
            record_id = str(rec["record_id"]) if rec else None
            entry = ledger.get(item.key_hash)
            if (
                entry and entry["status"] == "synced" and record_id
                and entry.get("target_record_id") == record_id
                and entry.get("data_hash") == item.source_hash
                and (rec.get("fields") or {}).get("采集时间") == item.collected_at_ms
            ):
                # 同批重试时内容哈希和实际采集时间都相同，才视为未变化；新批次即使
                # 指标相同，collected_at 也已前进，必须刷新“采集时间”并复用原飞书记录。
                counters["unchanged"] += 1
                continue
            # 先提交占位/认领，再碰外部系统。Create 时 record_id 为空，超时由下次列表回查。
            self._claim(conn, cur, item, table_id, record_id, run_token)
            try:
                if record_id:
                    result = self.client.update_record(self.app_token, table_id, record_id, item.fields)
                    counters["updated"] += 1
                else:
                    result = self.client.create_record(self.app_token, table_id, item.fields)
                    created = result.get("record") if isinstance(result, Mapping) else None
                    record_id = str((created or {}).get("record_id") or "")
                    if not record_id:
                        raise RuntimeError("飞书新增回执缺少 record_id")
                    counters["created"] += 1
            except Exception as exc:
                self._unknown(conn, cur, item.key_hash, item.data_type, table_id, exc)
                raise SyncError("feishu_write_unknown", f"{data_type} 飞书写入结果未知: {_utf8_len(exc)}") from exc
            self._synced(conn, cur, item.key_hash, item.data_type, table_id, record_id)
            existing[item.logical_key] = {"record_id": record_id, "fields": item.fields}
            ledger[item.key_hash] = {
                "target_record_id": record_id, "data_hash": item.source_hash, "data_id": item.data_id, "status": "synced",
            }

        # 只允许删除本店本日、由本同步账本管理且不在目标快照中的行。
        for key, rid, entry in stale_targets:
            self._deleting(conn, cur, entry["ledger_id"], run_token)
            try:
                self.client.delete_record(self.app_token, table_id, rid)
            except Exception as exc:
                self._unknown_delete(conn, cur, entry["ledger_id"], exc)
                raise SyncError("feishu_delete_unknown", f"{data_type} 飞书删除结果未知: {_utf8_len(exc)}") from exc
            self._deleted(conn, cur, entry["ledger_id"])
            entry["status"] = "deleted"
            entry["target_record_id"] = None
            counters["deleted"] += 1
            existing.pop(key, None)

        # 已不在目标表的账本行（例如超时但服务端其实未创建成功，或人工已删除）回写 deleted。
        live_ids = {str(record.get("record_id")) for record in existing.values()}
        for entry in ledger.values():
            if entry.get("status") not in ("synced", "sending", "unknown", "deleting"):
                continue
            if entry.get("target_record_id") and entry["target_record_id"] not in live_ids:
                self._deleted(conn, cur, entry["ledger_id"])
        return counters

    @staticmethod
    def _scope_ledger(cur: Any, data_type: str, table_id: str, shop_id: str, day: str) -> Dict[bytes, Dict[str, Any]]:
        """加载目标表在本店铺本日的历史账本（含发送中/未知），用于幂等与清理判断。"""
        cur.execute(
            "SELECT s.id AS ledger_id,s.target_record_id,s.status,s.data_hash,s.data_id,"
            "s.business_key_hash,s.batch_id,"
            "(SELECT d2.data FROM collect_data d2 WHERE d2.business_key_hash=s.business_key_hash "
            " AND d2.batch_id=s.batch_id LIMIT 1) AS sent_data "
            "FROM collect_sync_records s WHERE s.target_type=%s AND s.target_key=%s AND EXISTS "
            "(SELECT 1 FROM collect_data d WHERE d.business_key_hash=s.business_key_hash "
            " AND d.platform=%s AND d.data_type=%s AND d.scope_key=%s AND d.business_date=%s)",
            (data_type, table_id, PLATFORM, data_type, shop_id, day),
        )
        result: Dict[bytes, Dict[str, Any]] = {}
        for row in cur.fetchall():
            key_hash = _hash(row["business_key_hash"])
            result[key_hash] = {
                "ledger_id": int(row["ledger_id"]), "target_record_id": row.get("target_record_id"),
                "status": row.get("status"), "data_hash": _hash(row["data_hash"]) if row.get("data_hash") else None,
                "data_id": int(row["data_id"]) if row.get("data_id") is not None else None,
                "sent_data": row.get("sent_data"), "batch_id": row.get("batch_id"), "key_hash": key_hash,
            }
        return result

    @staticmethod
    def _claim(conn: Any, cur: Any, item: DesiredRow, table_id: str, record_id: Optional[str], run_token: str) -> None:
        cur.execute(
            "INSERT INTO collect_sync_records (data_id,batch_id,target_type,target_key,business_key_hash,"
            "data_hash,target_record_id,task_id,status,error_message) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'sending',NULL) "
            "ON DUPLICATE KEY UPDATE data_id=VALUES(data_id),batch_id=VALUES(batch_id),data_hash=VALUES(data_hash),"
            "target_record_id=VALUES(target_record_id),task_id=VALUES(task_id),status='sending',error_message=NULL,"
            "retry_count=retry_count+1,synced_at=NULL",
            (item.data_id, item.batch_id, item.data_type, table_id, item.key_hash, item.source_hash, record_id, run_token),
        )
        conn.commit()

    @staticmethod
    def _synced(conn: Any, cur: Any, key_hash: bytes, data_type: str, table_id: str, record_id: str) -> None:
        cur.execute(
            "UPDATE collect_sync_records SET status='synced',target_record_id=%s,error_message=NULL,"
            "synced_at=CURRENT_TIMESTAMP(3) WHERE target_type=%s AND target_key=%s AND business_key_hash=%s",
            (record_id, data_type, table_id, key_hash),
        )
        conn.commit()

    @staticmethod
    def _unknown(conn: Any, cur: Any, key_hash: bytes, data_type: str, table_id: str, error: Exception) -> None:
        cur.execute(
            "UPDATE collect_sync_records SET status='unknown',error_message=%s "
            "WHERE target_type=%s AND target_key=%s AND business_key_hash=%s",
            (_utf8_len(error), data_type, table_id, key_hash),
        )
        conn.commit()

    @staticmethod
    def _deleting(conn: Any, cur: Any, ledger_id: int, run_token: str) -> None:
        cur.execute(
            "UPDATE collect_sync_records SET status='deleting',task_id=%s,error_message=NULL,"
            "retry_count=retry_count+1 WHERE id=%s",
            (run_token, ledger_id),
        )
        conn.commit()

    @staticmethod
    def _unknown_delete(conn: Any, cur: Any, ledger_id: int, error: Exception) -> None:
        cur.execute(
            "UPDATE collect_sync_records SET status='unknown',error_message=%s WHERE id=%s",
            (_utf8_len(error), ledger_id),
        )
        conn.commit()

    @staticmethod
    def _deleted(conn: Any, cur: Any, ledger_id: int) -> None:
        cur.execute(
            "UPDATE collect_sync_records SET status='deleted',target_record_id=NULL,error_message=NULL,"
            "synced_at=CURRENT_TIMESTAMP(3) WHERE id=%s",
            (ledger_id,),
        )
        conn.commit()


def _default_sync() -> FeishuDailySync:
    """从当前应用的 .env 组装真实客户端；缺少任一凭据或库名立刻报配置错误。"""
    database = str(os.getenv("MYSQL_COLLECTION_DATABASE") or "").strip()
    if not database:
        raise SyncError("config_error", "缺少 MYSQL_COLLECTION_DATABASE，采集结果必须从统一采集库读取")
    app_id = str(os.getenv("FEISHU_APP_ID") or "").strip()
    app_secret = str(os.getenv("FEISHU_APP_SECRET") or "").strip()
    if not app_id or not app_secret:
        raise SyncError("config_error", "缺少 FEISHU_APP_ID / FEISHU_APP_SECRET")
    return FeishuDailySync(
        db=MysqlClient(database=database),
        client=BitableClient(app_id=app_id, app_secret=app_secret),
        app_token=str(os.getenv("PDD_DAILY_APP_TOKEN") or DEFAULT_APP_TOKEN),
        config_table_id=str(os.getenv("PDD_DAILY_CONFIG_TABLE_ID") or DEFAULT_CONFIG_TABLE_ID),
    )


def run_daily_feishu_sync(payload: Mapping[str, Any], *, sync: Optional[FeishuDailySync] = None) -> Dict[str, Any]:
    """调度入口：只读完整快照后同步飞书，返回可交给 恩零 的结果字典。"""
    try:
        result = (sync or _default_sync()).run(payload)
        if result.get("ok"):
            get_logger(JOB_NAME).info("步骤:飞书同步完成结果=%s", _json(result.get("tables", {})))
        else:
            get_logger(JOB_NAME).error("步骤:飞书同步失败 code=%s detail=%s", result.get("error_code"), result.get("error"))
        return result
    except SyncError as exc:
        get_logger(JOB_NAME).error("步骤:飞书同步失败 code=%s detail=%s", exc.code, _utf8_len(exc))
        return {"ok": False, "job": JOB_NAME, "status": "failed", "error_code": exc.code, "error": _utf8_len(exc)}
    except Exception as exc:  # noqa: BLE001 - 调度任务必须返回结构化失败，同时限制日志长度
        get_logger(JOB_NAME).error("步骤:飞书同步异常 detail=%s", _utf8_len(exc))
        return {"ok": False, "job": JOB_NAME, "status": "failed", "error_code": "sync_failed", "error": _utf8_len(exc)}
