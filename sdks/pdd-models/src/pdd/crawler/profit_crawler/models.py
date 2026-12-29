"""拼多多利润采集的字段模型与最小契约。

设计取舍：任务输入与业务记录使用 dataclass 固定形状；长编号按字符串保存，
避免商品 ID 进入浮点或 JS 安全整数范围。真正的落库字段仍以 ``collect_schemas``
登记的 JSON Schema 为准，本文件只负责业务侧最小校验。
"""

# dataclasses：标准库数据类，明确字段默认值并避免字典键拼写漂移。
from dataclasses import dataclass, field
# datetime：标准库日期类型，做业务日期分区。
from datetime import date
# decimal：校验金额/比例字符串，拒绝 NaN、Infinity 等脏数值。
from decimal import Decimal, InvalidOperation
# re：校验商品人数/转化率格式，并拒绝未解码的私用区字体字符。
import re
# datetime：校验统计日期是否为合法的 YYYY-MM-DD。
from datetime import date as date_type
# typing：标准库类型标注。
from typing import Any, Dict, List


# 默认一次采集覆盖原始需求里的全部利润数据：稳定成本推广明细、
# 全店托管汇总及商品明细、商品总成交明细。元组作为不可变常量，
# CollectionTask 每次用 list() 生成独立默认值，避免多个任务共享可变列表。
DEFAULT_SCOPES = ("stable_cost", "whole_shop", "product")


@dataclass(frozen=True)
class CollectionTask:
    """一次拼多多利润采集任务的最小输入。"""

    shop_id: str
    business_date: date
    # 恩零 未传 scopes 时，三类采集范围都在本次真实任务中执行。
    scopes: List[str] = field(default_factory=lambda: list(DEFAULT_SCOPES))
    dry_run: bool = False
    # 全店托管汇总接口需要 mall_id；未传时由采集器从列表行的 mallId 推导。
    mall_id: str = ""


@dataclass
class ProfitRecord:
    """转换成统一采集库前的业务记录。"""

    data_type: str
    scope_key: str
    business_key: Any
    business_date: date
    data: Dict[str, Any]
    schema_version: int = 1
    platform: str = "pdd"


# 四个利润数据来源类型；与 collect_schemas 的 platform + data_type + schema_version 对应。
DATA_TYPES = {
    "stable_cost_detail",
    "whole_shop_summary",
    "whole_shop_detail",
    "product_summary",
}

STABLE_COST_REQUIRED_FIELDS = (
    "goods_id",
    "promotion_status",
    "daily_budget",
    "target_roi",
    "spend",
    "net_gmv",
    "actual_roi",
    "net_orders",
)

# 全店托管商品明细在真实抓包里只有商品ID、推广状态、净交易额、净成交笔数
# 稳定返回；花费、净实际投产比等字段可能为 null，不能照搬稳定成本的必填集合，
# 否则真实全店托管数据会被误判为脏数据。其余数值存在时必须仍是有限数值。
WHOLE_SHOP_DETAIL_REQUIRED_FIELDS = (
    "goods_id",
    "promotion_status",
    "net_gmv",
    "net_orders",
)
WHOLE_SHOP_SUMMARY_REQUIRED_FIELDS = (
    "shop_id",
    "daily_budget",
    "target_roi",
    "spend",
    "net_gmv",
    "actual_roi",
    "net_orders",
)

# 商品总成交报表 v2：商品访客数、成交转化率来自动态字体，必须以字符串保存原值。
PRODUCT_SUMMARY_SCHEMA_VERSION = 2
PRODUCT_SUMMARY_REQUIRED_FIELDS = (
    "shop_id",
    "goods_id",
    "stat_date",
    "new_goods_visitors",
    "conversion_rate",
)
_PRODUCT_COUNT_PATTERN = re.compile(r"^(?:0|[1-9]\d*)(?:,\d{3})*$")
_PRODUCT_RATE_PATTERN = re.compile(r"^(?:\d[\d,]*(?:\.\d+)?|\.\d+)%?$")
_PRIVATE_USE_PATTERN = re.compile(r"[\ue000-\uf8ff]")


def _valid_number(value: Any, *, integer: bool = False) -> bool:
    """校验指标是可转换为有限十进制数的字符串或数字。"""

    if value is None or isinstance(value, bool):
        return False
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return False
    if not number.is_finite():
        return False
    return number == number.to_integral_value() if integer else True


def _validate_promotion_detail(data: Dict[str, Any], *, data_type: str) -> None:
    """校验稳定成本与全店托管共用形状的商品明细，按真实必需字段区分严格度。

    稳定成本要求预算/目标 ROI/花费/净实际投产比全部可解析；全店托管接口只稳定
    返回净交易额和净成交笔数，其余指标允许为 null，但只要非 null 就必须是有效
    有限数值。这样既能阻止 NaN/Infinity/文本混入，也不会误杀真实全店托管样例。
    """

    if data_type == "stable_cost_detail":
        required = STABLE_COST_REQUIRED_FIELDS
        non_null_numeric = ("daily_budget", "target_roi", "spend", "net_gmv", "actual_roi")
    else:
        required = WHOLE_SHOP_DETAIL_REQUIRED_FIELDS
        non_null_numeric = ("net_gmv",)
    missing = [name for name in required if name not in data]
    if missing:
        label = "稳定成本推广记录" if data_type == "stable_cost_detail" else "全店托管商品明细"
        raise ValueError(f"{label}缺少字段: {missing}")
    if not isinstance(data.get("goods_id"), str) or not data["goods_id"].strip():
        raise ValueError("商品ID必须是非空字符串")
    if not isinstance(data.get("promotion_status"), str) or not data["promotion_status"].strip():
        raise ValueError("推广状态必须是非空字符串")
    for name in non_null_numeric:
        if not _valid_number(data.get(name)):
            raise ValueError(f"{name} 不是有效数值: {data.get(name)!r}")
    if data_type == "whole_shop_detail":
        for name in ("daily_budget", "target_roi", "spend", "actual_roi"):
            if data.get(name) is not None and not _valid_number(data.get(name)):
                raise ValueError(f"{name} 不是有效数值或 null: {data.get(name)!r}")
    if not _valid_number(data.get("net_orders"), integer=True):
        raise ValueError(f"net_orders 必须是非负整数数值: {data.get('net_orders')!r}")
    if Decimal(str(data["net_orders"])) < 0:
        raise ValueError("net_orders 不能为负数")


def validate_record(record: ProfitRecord) -> None:
    """校验业务契约，防止字段缺失、类型错误或非有限数值进入采集库。"""

    if record.data_type not in DATA_TYPES:
        raise ValueError(f"未知 data_type: {record.data_type}")
    if not record.scope_key:
        raise ValueError("scope_key 不能为空")
    if record.business_key in (None, "", [], {}):
        raise ValueError("business_key 不能为空")
    if not isinstance(record.data, dict):
        raise TypeError("data 必须是 JSON 对象")
    if int(record.schema_version) < 1:
        raise ValueError("schema_version 必须从 1 开始")
    if record.data_type == "stable_cost_detail":
        _validate_promotion_detail(record.data, data_type="stable_cost_detail")
    if record.data_type == "whole_shop_detail":
        _validate_promotion_detail(record.data, data_type="whole_shop_detail")
    if record.data_type == "whole_shop_summary":
        data = record.data
        missing = [name for name in WHOLE_SHOP_SUMMARY_REQUIRED_FIELDS if name not in data]
        if missing:
            raise ValueError(f"全店托管汇总记录缺少字段: {missing}")
        if not isinstance(data.get("shop_id"), str) or not data["shop_id"].strip():
            raise ValueError("shop_id 必须是非空字符串")
        for name in ("daily_budget", "target_roi", "spend", "net_gmv", "actual_roi"):
            if not _valid_number(data.get(name)):
                raise ValueError(f"{name} 不是有效数值: {data.get(name)!r}")
        if not _valid_number(data.get("net_orders"), integer=True):
            raise ValueError(f"net_orders 必须是非负整数数值: {data.get('net_orders')!r}")
        if Decimal(str(data["net_orders"])) < 0:
            raise ValueError("net_orders 不能为负数")
        for name in ("mall_id", "plan_id"):
            if name in data and not isinstance(data[name], str):
                raise ValueError(f"{name} 必须是字符串")
    if record.data_type == "product_summary":
        # 商品数据接口的指标是动态字体字符串；schema_version=2 固定承载已解码值，
        # 旧 v1 记录仅用于历史保留，不和新结构混写。
        if int(record.schema_version) != PRODUCT_SUMMARY_SCHEMA_VERSION:
            raise ValueError(
                f"product_summary 记录必须使用 schema_version={PRODUCT_SUMMARY_SCHEMA_VERSION}"
            )
        data = record.data
        missing = [name for name in PRODUCT_SUMMARY_REQUIRED_FIELDS if name not in data]
        if missing:
            raise ValueError(f"商品总成交记录缺少字段: {missing}")
        for name in ("shop_id", "goods_id", "stat_date"):
            value = data.get(name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} 必须是非空字符串")
        if _PRIVATE_USE_PATTERN.search(data["goods_id"]):
            raise ValueError("goods_id 包含未解码的私用区字符")
        try:
            stat_date = date_type.fromisoformat(data["stat_date"])
        except ValueError as exc:
            raise ValueError(f"stat_date 不是合法的 YYYY-MM-DD: {data['stat_date']!r}") from exc
        # 业务日期决定下游快照分区；响应中的统计日期必须与任务日期一致，
        # 防止接口延迟返回前一天数据时被写到错误日期或混入当日快照。
        if stat_date != record.business_date:
            # 两个日期都不是敏感数据；把实际返回值带入错误，运维才能区分
            # “平台尚未刷新到目标日”与“请求参数未生效返回了其他日期”。
            raise ValueError(
                "stat_date 与记录业务日期不一致: "
                f"平台返回 {data['stat_date']!r}，任务请求 {record.business_date.isoformat()!r}"
            )
        visitors = data.get("new_goods_visitors")
        rate = data.get("conversion_rate")
        if not isinstance(visitors, str) or not _PRODUCT_COUNT_PATTERN.fullmatch(visitors):
            raise ValueError(f"new_goods_visitors 解码后不是非负整数字符串: {visitors!r}")
        if not isinstance(rate, str) or not _PRODUCT_RATE_PATTERN.fullmatch(rate):
            raise ValueError(f"conversion_rate 解码后不是有效百分比/数值字符串: {rate!r}")
        for name in ("goods_name", "goods_pv"):
            if name in data and not isinstance(data[name], str):
                raise ValueError(f"{name} 必须是字符串")
        for name, value in (("goods_name", data.get("goods_name")), ("goods_pv", data.get("goods_pv"))):
            if isinstance(value, str) and _PRIVATE_USE_PATTERN.search(value):
                raise ValueError(f"{name} 包含未解码的私用区字符")
        if "decoded_fields" in data:
            decoded_fields = data["decoded_fields"]
            if not isinstance(decoded_fields, dict) or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in decoded_fields.items()
            ):
                raise ValueError("decoded_fields 必须是字符串到字符串的对象")
            if any(_PRIVATE_USE_PATTERN.search(value) for value in decoded_fields.values()):
                raise ValueError("decoded_fields 中仍包含未解码的私用区字符")
        if "raw" in data and not isinstance(data["raw"], dict):
            raise ValueError("raw 必须是原始响应行对象")
