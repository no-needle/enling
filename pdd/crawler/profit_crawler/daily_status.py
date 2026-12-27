"""拼多多每日采集的飞书运行状态台账。

职责
----
1. 把「店铺 × 数据类型」单元任务写进采集任务日志表，同一单元的 RETRY 覆盖同一行。
2. 单元开始前写「运行中」，结束后按真实采集结果写「成功 / 失败 / 空数据」。
3. 汇总同一运行、同一店铺的所有单元状态，回写到店铺采集配置表的最近状态。

设计取舍
--------
- 日志表是单元状态的权威记录；配置表只是店铺级看板，汇总失败不应推翻已写入的
  单元结果。因此单元日志写入失败会抛错，配置表看板刷新失败只返回 warning。
- 「采集范围」是业务大类（全店托管同时包含汇总和商品明细），不能唯一标识任务；
  日志主键使用规范化 ``unit_key``（包含 run_id、shop_id、data_type）。
- 飞书 text 字段可能是普通字符串或富文本分段数组，统一在这里归一化。
"""

# os：读取飞书应用凭据和可覆盖的表 ID。
import os
# time：生成飞书日期字段需要的毫秒时间戳；测试可注入时钟。
import time
# datetime：把业务日期转为中国时区零点，避免日期字段跨时区显示成前一天。
from datetime import date, datetime, time as datetime_time, timedelta, timezone
# typing：标准库类型标注。
from typing import Any, Dict, Iterable, List, Mapping

from common.feishu.bitable import BitableClient
from common.runlog import get_logger

LOGGER = get_logger("pdd_daily_unit")

DEFAULT_APP_TOKEN = "CRF6bXhFcaJ7QiscsCAcijkBnMf"
DEFAULT_CONFIG_TABLE_ID = "tblHb2Z9BMmnowLM"
DEFAULT_LOG_TABLE_ID = "tblzpfIbt7hThXf6"

# 飞书配置表白名单中的中文选项 → 实际落库的数据类型。
# BI利润目前没有对应采集器，计划任务会把它放进 skipped，不能伪装成已采集。
SCOPE_DATA_TYPES: Dict[str, tuple[str, ...]] = {
    "稳定成本推广": ("stable_cost_detail",),
    "全店托管": ("whole_shop_summary", "whole_shop_detail"),
    "商品总成交": ("product_summary",),
}
UNSUPPORTED_SCOPES = ("BI利润",)
DATA_TYPE_SCOPE: Dict[str, str] = {
    data_type: scope
    for scope, data_types in SCOPE_DATA_TYPES.items()
    for data_type in data_types
}
VALID_DATA_TYPES = tuple(DATA_TYPE_SCOPE)
# 数据类型 → pdd_crawler 既有 scopes 英文名，单元仍需保留该范围才能由原管线路由。
DATA_TYPE_JOB_SCOPE: Dict[str, str] = {
    "stable_cost_detail": "stable_cost",
    "whole_shop_summary": "whole_shop",
    "whole_shop_detail": "whole_shop",
    "product_summary": "product",
}

STATUS_RUNNING = "运行中"
STATUS_SUCCESS = "成功"
STATUS_FAILED = "失败"
STATUS_EMPTY = "空数据"
STATUS_WAIT = "未采集"

CHINA_TZ = timezone(timedelta(hours=8))


class StatusWriteError(RuntimeError):
    """飞书单元日志写入失败；与采集失败区分，便于结果里标明失败阶段。"""


def now_ms() -> int:
    """返回当前 Unix 毫秒时间。"""

    return int(time.time() * 1000)


def date_to_ms(day: str) -> int:
    """把 YYYY-MM-DD 转成中国时区当日零点的毫秒时间，供飞书日期字段使用。"""

    parsed = date.fromisoformat(str(day))
    local_midnight = datetime.combine(parsed, datetime_time.min, tzinfo=CHINA_TZ)
    return int(local_midnight.timestamp() * 1000)


def make_unit_key(run_id: str, shop_id: str, data_type: str) -> str:
    """生成同轮同店同类型唯一的日志主键；重试沿用同一键，不新增重复行。"""

    return f"{run_id}:{shop_id}:{data_type}"


def plain_text(value: Any) -> str:
    """归一化飞书文本/单选/富文本字段，返回去掉首尾空白的字符串。"""

    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value).strip()
    if isinstance(value, (list, tuple)):
        # 多选是字符串数组，用逗号分隔；富文本是包含 text 的字典数组，直接拼接。
        if all(isinstance(part, str) for part in value):
            return ",".join(part.strip() for part in value if part.strip())
        return "".join(plain_text(part) for part in value).strip()
    if isinstance(value, Mapping):
        for key in ("text", "name", "value"):
            if key in value:
                return plain_text(value[key])
    return str(value).strip()


def parse_scopes(value: Any) -> List[str]:
    """把飞书多选或手工逗号串整理成去重后的采集范围列表。"""

    if value is None:
        raw: List[Any] = []
    elif isinstance(value, str):
        raw = value.replace("，", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = [value]
    result: List[str] = []
    for part in raw:
        text = plain_text(part)
        if text and text not in result:
            result.append(text)
    return result


def is_enabled(value: Any) -> bool:
    """兼容飞书复选框的布尔值和字符串写法。"""

    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def expected_data_types(scopes: Iterable[str]) -> List[str]:
    """按配置表范围顺序展开 supported data types，并去重。"""

    result: List[str] = []
    for scope in scopes:
        for data_type in SCOPE_DATA_TYPES.get(scope, ()):
            if data_type not in result:
                result.append(data_type)
    return result


def default_status_book() -> "DailyStatusBook":
    """加载 pdd 包环境变量后构造真实飞书台账客户端。"""

    from common.envload import load_envs

    load_envs("pdd")
    app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
    app_secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
    if not app_id or not app_secret:
        raise StatusWriteError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET，无法回写每日采集状态")
    client = BitableClient(app_id=app_id, app_secret=app_secret)
    return DailyStatusBook(client=client)


class DailyStatusBook:
    """飞书两张状态表的读写门面；``client`` 可注入替身做离线单测。"""

    def __init__(
        self,
        *,
        client: Any | None = None,
        app_token: str | None = None,
        config_table_id: str | None = None,
        log_table_id: str | None = None,
        clock: Any = now_ms,
    ) -> None:
        if client is None:
            client = BitableClient(
                app_id=os.getenv("FEISHU_APP_ID", ""),
                app_secret=os.getenv("FEISHU_APP_SECRET", ""),
            )
        self.client = client
        self.app_token = app_token or os.getenv("PDD_DAILY_APP_TOKEN") or DEFAULT_APP_TOKEN
        self.config_table_id = config_table_id or os.getenv("PDD_DAILY_CONFIG_TABLE_ID") or DEFAULT_CONFIG_TABLE_ID
        self.log_table_id = log_table_id or os.getenv("PDD_DAILY_LOG_TABLE_ID") or DEFAULT_LOG_TABLE_ID
        self.clock = clock

    def _list(self, table_id: str) -> List[Dict[str, Any]]:
        rows = self.client.list_records(self.app_token, table_id, page_size=100, max_pages=None)
        if not isinstance(rows, list):
            raise StatusWriteError(f"飞书表 {table_id} 返回的记录格式错误")
        return rows

    @staticmethod
    def _find_by_field(rows: Iterable[Mapping[str, Any]], field: str, expected: str) -> Mapping[str, Any] | None:
        for row in rows:
            fields = row.get("fields")
            if isinstance(fields, Mapping) and plain_text(fields.get(field)) == expected:
                return row
        return None

    def _upsert(self, table_id: str, rows: List[Dict[str, Any]], key: str, key_value: str,
                fields: Dict[str, Any]) -> str:
        existing = self._find_by_field(rows, key, key_value)
        if existing is not None:
            record_id = str(existing.get("record_id") or "").strip()
            if not record_id:
                raise StatusWriteError(f"飞书表 {table_id} 命中记录但缺少 record_id")
            self.client.update_record(self.app_token, table_id, record_id, fields)
            return record_id
        created = self.client.create_record(self.app_token, table_id, fields)
        record = created.get("record") if isinstance(created, Mapping) else None
        record_id = str(record.get("record_id") or "").strip() if isinstance(record, Mapping) else ""
        if not record_id:
            raise StatusWriteError(f"飞书表 {table_id} 新增记录未返回 record_id")
        rows.append({"record_id": record_id, "fields": dict(fields)})
        return record_id

    def _find_config(self, item: Mapping[str, Any], config_rows: List[Dict[str, Any]]) -> Mapping[str, Any] | None:
        expected_id = str(item.get("config_record_id") or "").strip()
        if expected_id:
            for row in config_rows:
                if str(row.get("record_id") or "") == expected_id:
                    return row
        return self._find_by_field(config_rows, "店铺ID", str(item.get("shop_id") or ""))

    def begin(self, item: Mapping[str, Any]) -> Dict[str, Any]:
        """写单元「运行中」；日志成功后尽力刷新配置表看板。"""

        unit_key = str(item["unit_key"])
        shop_id = str(item["shop_id"])
        data_type = str(item["data_type"])
        scope_label = DATA_TYPE_SCOPE[data_type]
        started_at = int(self.clock())
        log_fields: Dict[str, Any] = {
            "任务ID": unit_key,
            "运行ID": str(item["run_id"]),
            "店铺ID": shop_id,
            "统计日期": date_to_ms(str(item["run_date"])),
            "采集范围": scope_label,
            "开始时间": started_at,
            # 显式置空，防止上一次重试残留的结束时间和错误信息误导看板。
            "结束时间": None,
            "状态": STATUS_RUNNING,
            "记录数": 0,
            "错误信息": "",
            "批次ID": "",
        }
        try:
            log_rows = self._list(self.log_table_id)
            log_record_id = self._upsert(self.log_table_id, log_rows, "任务ID", unit_key, log_fields)
        except Exception as exc:
            raise StatusWriteError(f"写入采集任务日志（运行中）失败: {exc}") from exc
        warnings: List[str] = []
        try:
            config_rows = self._list(self.config_table_id)
            config_row = self._find_config(item, config_rows)
            if config_row is not None:
                config_id = str(config_row["record_id"])
                self.client.update_record(self.app_token, self.config_table_id, config_id, {
                    "最近采集时间": started_at,
                    "最近采集状态": STATUS_RUNNING,
                    "失败原因": "",
                })
        except Exception as exc:
            warning = f"刷新店铺配置表看板失败: {exc}"
            warnings.append(warning)
            LOGGER.warning("步骤:每日采集状态看板 warning=%s", warning)
        return {"log_record_id": log_record_id, "warnings": warnings}

    def finish(
        self,
        item: Mapping[str, Any],
        *,
        ok: bool,
        record_count: int,
        batch_ids: Iterable[str] = (),
        error: str = "",
    ) -> Dict[str, Any]:
        """写单元终态并聚合刷新店铺看板；日志失败抛错，看板失败记 warning。"""

        unit_key = str(item["unit_key"])
        shop_id = str(item["shop_id"])
        run_id = str(item["run_id"])
        data_type = str(item["data_type"])
        count = max(0, int(record_count or 0))
        if not ok:
            final_status = STATUS_FAILED
        elif count == 0:
            final_status = STATUS_EMPTY
        else:
            final_status = STATUS_SUCCESS
        finished_at = int(self.clock())
        message = " ".join(str(error or "").split())[:800]
        clean_batches = [str(value).strip() for value in batch_ids if str(value).strip()]
        log_fields: Dict[str, Any] = {
            "结束时间": finished_at,
            "状态": final_status,
            "记录数": count,
            "错误信息": message,
            "批次ID": ",".join(clean_batches)[:2000],
        }
        try:
            log_rows = self._list(self.log_table_id)
            log_record_id = self._upsert(self.log_table_id, log_rows, "任务ID", unit_key, log_fields)
        except Exception as exc:
            raise StatusWriteError(f"写入采集任务日志（{final_status}）失败: {exc}") from exc
        warnings: List[str] = []
        try:
            config_rows = self._list(self.config_table_id)
            config_row = self._find_config(item, config_rows)
            if config_row is not None:
                config_id = str(config_row["record_id"])
                config_fields = config_row.get("fields") if isinstance(config_row.get("fields"), Mapping) else {}
                expected = expected_data_types(parse_scopes(config_fields.get("采集范围")))
                # 日志可能很多，但只读取同一轮、同一店铺的单元做聚合。
                current_logs = self._list(self.log_table_id)
                by_key: Dict[str, Mapping[str, Any]] = {}
                for row in current_logs:
                    f = row.get("fields") if isinstance(row.get("fields"), Mapping) else {}
                    if plain_text(f.get("运行ID")) != run_id or plain_text(f.get("店铺ID")) != shop_id:
                        continue
                    key_value = plain_text(f.get("任务ID"))
                    if key_value:
                        by_key[key_value] = f
                statuses: List[str] = []
                errors: List[str] = []
                missing = False
                for expected_type in expected:
                    expected_key = make_unit_key(run_id, shop_id, expected_type)
                    row_fields = by_key.get(expected_key)
                    if row_fields is None:
                        missing = True
                        continue
                    row_status = plain_text(row_fields.get("状态"))
                    statuses.append(row_status)
                    if row_status == STATUS_FAILED:
                        row_error = plain_text(row_fields.get("错误信息")) or "采集失败"
                        errors.append(f"{expected_type}: {row_error}")
                if missing or not statuses or any(st not in {STATUS_SUCCESS, STATUS_FAILED, STATUS_EMPTY} for st in statuses):
                    summary_status = STATUS_RUNNING
                elif any(st == STATUS_FAILED for st in statuses):
                    summary_status = STATUS_FAILED
                elif all(st == STATUS_EMPTY for st in statuses):
                    summary_status = STATUS_EMPTY
                elif any(st == STATUS_SUCCESS for st in statuses):
                    summary_status = STATUS_SUCCESS
                else:
                    summary_status = STATUS_RUNNING
                self.client.update_record(self.app_token, self.config_table_id, config_id, {
                    "最近采集时间": finished_at,
                    "最近采集状态": summary_status,
                    "失败原因": "；".join(errors)[:800],
                })
        except Exception as exc:
            warning = f"刷新店铺配置表看板失败: {exc}"
            warnings.append(warning)
            LOGGER.warning("步骤:每日采集状态看板 warning=%s", warning)
        return {"log_record_id": log_record_id, "final_status": final_status, "warnings": warnings}
