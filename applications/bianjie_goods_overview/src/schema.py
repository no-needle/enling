# -*- coding: utf-8 -*-
"""商品总览 v1 的 JSON Schema 生成器。

每个导出字段都带中文指标名。由于两行表头展开后有两个“商品id”，
字段键采用 ``Excel列字母_指标名``，例如 ``A_商品id`` 与 ``EL_商品id``。
数值、百分比和“--”占位在不同日期可能混用字符串/数值，因此明细单元格
统一允许 string、number、null；真正的业务主键 product_id 则要求非空字符串。
"""

# copy：schema 的嵌套字典不共享可变对象，避免调用方修改全局定义。
from copy import deepcopy

# goods_overview_columns.COLUMNS 是实测导出的 488 列清单（列字母、中文表头、实测类型）。
from applications.bianjie_goods_overview.src.goods_overview_columns import COLUMNS

# 与统一采集库 collect_schemas.data_type / schema_version 保持一致。
from bianjie.collect.constants import DATA_TYPE, PLATFORM, SCHEMA_VERSION

DESCRIPTION = "边界BI商品总览多店铺全量明细（官方导出XLSX，一行一个商品）"


def build_goods_overview_schema() -> dict:
    """构造可登记到 collect_schemas 的 JSON Schema 对象。"""

    properties = {}
    for letter, header, _observed_types in COLUMNS:
        properties[f"{letter}_{header}"] = {
            "type": ["string", "number", "null"],
            "description": header,
        }
    required_fields = [f"{letter}_{header}" for letter, header, _ in COLUMNS]
    return {
        "type": "object",
        "description": DESCRIPTION,
        "additionalProperties": False,
        "required": ["product_id", "product_name", "channel", "shop", "fields"],
        "properties": {
            "product_id": {
                "type": "string",
                "minLength": 1,
                "description": "商品ID（导出表A列，长编号保留字符串）",
            },
            "product_name": {"type": "string", "description": "商品名称（B列）"},
            "channel": {"type": "string", "description": "渠道/平台（E列）"},
            "shop": {"type": "string", "description": "店铺名称（F列）"},
            "fields": {
                "type": "object",
                "description": "官方导出XLSX的全部488个明细字段，键为列字母+有效表头",
                "additionalProperties": False,
                "required": required_fields,
                "properties": properties,
            },
        },
    }


GOODS_OVERVIEW_SCHEMA = build_goods_overview_schema()


def schema_definition() -> tuple[str, str, int, str, dict]:
    """返回登记所需的固定元组；Schema 每次深拷贝，防止调用方污染缓存。"""

    return PLATFORM, DATA_TYPE, SCHEMA_VERSION, DESCRIPTION, deepcopy(GOODS_OVERVIEW_SCHEMA)
