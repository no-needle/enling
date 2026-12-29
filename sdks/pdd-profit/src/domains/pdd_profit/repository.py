"""统一采集库落库适配。

本模块只负责本地业务批次：创建批次、登记分片、调用公共 ``save_records`` 并在
同一事务内完成。不修改 ``taskhub_collection.repository``，也不直接建业务表。
"""

# json：把 Schema 对象序列化为 JSON 字符串写入 collect_schemas。
import json
# os：读取根配置中的统一采集库名称。
import os
# uuid：每次采集生成独立 32 位批次编号。
import uuid
# datetime：从业务日期对象取 ISO 日期字符串。
from datetime import date
# pathlib：定位与包一起维护的 Schema 登记 SQL。
from pathlib import Path
# typing：类型标注。
from typing import Any, Iterable, Optional

# common 公共采集仓储与 MySQL 客户端：统一落库入口。
from taskhub_collection.repository import save_records
from taskhub_db import MysqlClient

from pdd.crawler.profit_crawler.models import ProfitRecord, validate_record

# 稳定成本推广字段 Schema，与 collectors._normalize_promotion_row 的输出对应。
STABLE_COST_DETAIL_SCHEMA = {
    "type": "object",
    "description": "拼多多稳定成本推广商品明细",
    "required": [
        "goods_id",
        "promotion_status",
        "daily_budget",
        "target_roi",
        "spend",
        "net_gmv",
        "actual_roi",
        "net_orders",
    ],
    "properties": {
        "shop_id": {"type": "string", "description": "店铺范围标识"},
        "goods_id": {"type": "string", "description": "商品ID，长编号按字符串保存"},
        "ad_id": {"type": "string", "description": "推广计划商品广告ID"},
        "plan_id": {"type": "string", "description": "推广计划ID"},
        "goods_name": {"type": "string", "description": "商品名称"},
        "ad_group_id": {"type": "string", "description": "推广分组ID"},
        "ad_group_name": {"type": "string", "description": "推广分组名称"},
        "promotion_status": {"type": "string", "description": "推广状态文案"},
        "promotion_status_code": {"type": ["integer", "null"], "description": "平台原始推广状态码"},
        "daily_budget": {"type": ["string", "number", "null"], "description": "预算日限额，保留平台十进制原值"},
        "target_roi": {"type": ["string", "number", "null"], "description": "目标ROI"},
        "spend": {"type": ["string", "number", "null"], "description": "花费"},
        "net_gmv": {"type": ["string", "number", "null"], "description": "净交易额"},
        "actual_roi": {"type": ["string", "number", "null"], "description": "净实际投产比（orderSpendNetRoi）"},
        "net_orders": {"type": ["integer", "number", "null"], "description": "净成交笔数"},
        "metrics": {"type": "object", "description": "reportInfo 全量指标，金额和比例保留字符串原值"},
        "raw": {"type": "object", "description": "平台返回的原始广告行，保留全部可采集字段"},
    },
}

# 全店托管汇总 Schema，与 WholeShopCollector 输出对应。
WHOLE_SHOP_SUMMARY_SCHEMA = {
    "type": "object",
    "description": "拼多多全店托管每日汇总",
    "required": ["shop_id", "daily_budget", "target_roi", "spend", "net_gmv", "actual_roi", "net_orders"],
    "properties": {
        "shop_id": {"type": "string", "description": "店铺范围标识"},
        "mall_id": {"type": "string", "description": "拼多多店铺mall_id"},
        "plan_id": {"type": "string", "description": "全店托管计划ID"},
        "daily_budget": {"type": ["string", "number", "null"], "description": "总预算日限额"},
        "target_roi": {"type": ["string", "number", "null"], "description": "总净目标投产比"},
        "spend": {"type": ["string", "number", "null"], "description": "总花费"},
        "net_gmv": {"type": ["string", "number", "null"], "description": "净交易额"},
        "actual_roi": {"type": ["string", "number", "null"], "description": "净实际投产比"},
        "net_orders": {"type": ["integer", "number", "null"], "description": "净成交笔数"},
        "metrics": {"type": "object", "description": "queryRangeReport.sumReport 全量指标"},
        "raw_plan": {"type": "object", "description": "全店托管 planInfo 原始数据"},
    },
}

# 全店托管商品明细复用稳定成本推广商品字段结构，仅业务类型不同。
WHOLE_SHOP_DETAIL_SCHEMA = STABLE_COST_DETAIL_SCHEMA

# 商品总成交明细 v1：保留首次上线时的宽泛定义，历史批次仍可按原版本读取。
PRODUCT_SUMMARY_SCHEMA_V1 = {
    "type": "object",
    "description": "拼多多商品总成交明细",
    "required": ["shop_id", "goods_id", "new_goods_visitors", "conversion_rate"],
    "properties": {
        "shop_id": {"type": "string", "description": "店铺范围标识"},
        "goods_id": {"type": "string", "description": "商品ID"},
        "new_goods_visitors": {"type": ["string", "number", "null"], "description": "新增商品访客数"},
        "conversion_rate": {"type": ["string", "number", "null"], "description": "成交转化率"},
        "raw": {"type": "object", "description": "原始响应行"},
    },
}

# 商品总成交明细 v2：真实接口已接通，新增统计日期与动态字体解码后的稳定字段。
# 两个指标固定为字符串，保留页面原值（访客数含千分位、转化率含百分号），避免
# 浮点误差；decoded_fields 收齐原始行里所有被动态字体替换的指标明文。
PRODUCT_SUMMARY_SCHEMA = {
    "type": "object",
    "description": "拼多多商品总成交明细（动态字体解码）",
    "required": [
        "shop_id",
        "goods_id",
        "stat_date",
        "new_goods_visitors",
        "conversion_rate",
    ],
    "properties": {
        "shop_id": {"type": "string", "description": "店铺范围标识"},
        "goods_id": {"type": "string", "description": "商品ID"},
        "goods_name": {"type": "string", "description": "商品名称"},
        "stat_date": {"type": "string", "description": "统计日期 YYYY-MM-DD"},
        "new_goods_visitors": {
            "type": "string",
            "description": "新增商品访客数（平台页面：商品访客数，原始字段 goodsUv；解码后的非负整数字符串）",
        },
        "conversion_rate": {
            "type": "string",
            "description": "成交转化率（原始字段 goodsVcr；解码后的百分比字符串）",
        },
        "goods_pv": {"type": "string", "description": "商品浏览量（原始字段 goodsPv，可选）"},
        "decoded_fields": {
            "type": "object",
            "description": "原始行中所有动态字体字段的明文映射，键为字段路径",
            "additionalProperties": {"type": "string"},
        },
        "raw": {"type": "object", "description": "原始响应行（保留全部可采集字段）"},
    },
}

SCHEMAS = {
    "stable_cost_detail": ("拼多多稳定成本推广商品明细", STABLE_COST_DETAIL_SCHEMA),
    "whole_shop_summary": ("拼多多全店托管每日汇总", WHOLE_SHOP_SUMMARY_SCHEMA),
    "whole_shop_detail": ("拼多多全店托管商品明细", WHOLE_SHOP_DETAIL_SCHEMA),
    "product_summary": ("拼多多商品总成交明细", PRODUCT_SUMMARY_SCHEMA),
}

# 每个业务类型当前定义的全部版本；v1 永远保留，只追加新版本。
SCHEMA_VERSIONS = {
    "stable_cost_detail": (1,),
    "whole_shop_summary": (1,),
    "whole_shop_detail": (1,),
    "product_summary": (1, 2),
}


def _schema_for(data_type: str, schema_version: int) -> tuple[str, dict[str, Any]]:
    """按业务类型和版本取 Schema；未知版本直接报错，避免写错结构。"""

    versions = SCHEMA_VERSIONS.get(data_type)
    if versions is None:
        raise ValueError(f"未登记 Schema 的 data_type: {data_type}")
    if schema_version not in versions:
        raise ValueError(
            f"{data_type} 仅定义 schema_version={versions}，收到: {schema_version}"
        )
    if data_type == "product_summary":
        if schema_version == 2:
            return "拼多多商品总成交明细（动态字体解码）", PRODUCT_SUMMARY_SCHEMA
        return "拼多多商品总成交明细", PRODUCT_SUMMARY_SCHEMA_V1
    return SCHEMAS[data_type]


def register_schema(cur: Any, data_type: str, schema_version: int = 1) -> None:
    """幂等登记 collect_schemas；重复版本保留历史定义。"""

    version = int(schema_version)
    description, schema = _schema_for(data_type, version)
    schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    cur.execute(
        "INSERT INTO collect_schemas(platform,data_type,schema_version,description,schema_json) "
        "SELECT %s,%s,%s,%s,%s WHERE NOT EXISTS ("
        "SELECT 1 FROM collect_schemas WHERE platform=%s AND data_type=%s AND schema_version=%s)",
        ("pdd", data_type, version, description, schema_text,
         "pdd", data_type, version),
    )


class CollectionStore:
    """按一次业务快照写入统一采集库。"""

    def __init__(self, db: Any | None = None, *, database: str | None = None) -> None:
        if db is None:
            selected = (database or os.getenv("MYSQL_COLLECTION_DATABASE") or "").strip()
            if not selected:
                raise RuntimeError("缺少 MYSQL_COLLECTION_DATABASE，采集结果必须写入统一采集库")
            db = MysqlClient(database=selected)
        self.db = db

    def register_schemas(self) -> None:
        """登记当前采集流程用到的所有 Schema 版本。"""

        with self.db.connection() as (conn, cur):
            try:
                for data_type, versions in SCHEMA_VERSIONS.items():
                    for version in versions:
                        register_schema(cur, data_type, version)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def save_snapshot(
        self,
        records: Iterable[ProfitRecord],
        *,
        data_type: str,
        scope_key: str,
        business_date: date,
        task_id: str | None = None,
        device_id: str | None = None,
        run_id: str | None = None,
        job_name: str = "pdd_crawler",
        schema_version: int | None = None,
    ) -> dict[str, Any]:
        """写入一个数据类型的完整快照；返回 batch_id 和写入条数。

        每条业务记录通过公共 ``save_records`` 写入；空结果也会生成并完成一个空
        批次，保证当日旧快照能被明确的空快照覆盖。
        """

        materialized = list(records)
        for record in materialized:
            validate_record(record)
            if record.data_type != data_type:
                raise ValueError(f"记录 data_type 不一致: {record.data_type} != {data_type}")
            if record.scope_key != scope_key:
                raise ValueError("记录 scope_key 与批次范围不一致")
            if record.business_date != business_date:
                raise ValueError("记录业务日期与批次日期不一致")
        # 未显式指定版本时由记录推导；空快照按该数据类型当前最新版本登记。
        # 这样 job 不会把 product_summary 误写成 v1，也保留旧调用方默认 v1 的兼容。
        if schema_version is None:
            record_versions = {int(record.schema_version) for record in materialized}
            if len(record_versions) > 1:
                raise ValueError("同一批次记录的 schema_version 不一致")
            schema_version = (
                record_versions.pop()
                if record_versions
                else max(SCHEMA_VERSIONS[data_type])
            )
        schema_version = int(schema_version)
        if schema_version not in SCHEMA_VERSIONS.get(data_type, ()):
            raise ValueError(f"{data_type} 不支持 schema_version={schema_version}")
        for record in materialized:
            if int(record.schema_version) != schema_version:
                raise ValueError("记录 schema_version 与保存版本不一致")
        # 接入前先确认字段结构已登记；重复调用幂等。
        self.register_schemas()
        batch_id = uuid.uuid4().hex
        part_key = "all"
        day = business_date.isoformat()
        with self.db.connection() as (conn, cur):
            try:
                cur.execute(
                    "INSERT INTO collect_batches(batch_id,job_name,platform,data_type,scope_key,shop_key,"
                    "root_task_id,run_id,start_date,end_date,collect_mode,expected_count,total_parts,status) "
                    "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'snapshot',%s,1,'running')",
                    (batch_id, job_name, "pdd", data_type, scope_key, scope_key,
                     task_id, run_id, day, day, len(materialized)),
                )
                cur.execute(
                    "INSERT INTO collect_parts(batch_id,part_key,part_type,status) VALUES(%s,%s,'object','pending')",
                    (batch_id, part_key),
                )
                count = save_records(
                    cur,
                    batch_id,
                    part_key,
                    [(record.business_key, record.data) for record in materialized],
                    platform="pdd",
                    data_type=data_type,
                    scope_key=scope_key,
                    business_date=day,
                    task_id=task_id,
                    device_id=device_id,
                    run_id=run_id,
                    part_type="object",
                    schema_version=schema_version,
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return {"batch_id": batch_id, "count": count}
