# -*- coding: utf-8 -*-
"""商品总览采集的稳定来源标识、店铺范围与业务类型。

为什么店铺清单和 scope_key 放在代码里：每日任务必须使用与页面一致的
32 个店铺范围；把范围规范化后计算摘要，未来清单变化会自动形成新范围，
不会拿不同店铺口径的两天数据当作同一快照比较。
"""

# hashlib/sha256：为完整店铺清单生成稳定的短摘要，不保存任何登录凭据。
import hashlib
# json：按平台和店铺 ID 的固定顺序生成规范化字符串。
import json

# 统一采集库中本来源的三个稳定维度；下游 read_latest 使用相同值。
PLATFORM = "bianjie"
DATA_TYPE = "goods_overview"
SCHEMA_VERSION = 1
JOB_NAME = "bianjie_goods_overview"

# 与商品总览页全部店铺筛选一致；长编号保留字符串，防止大整数精度丢失。
SHOP_LIST = (
    {"platform": "TM", "shopId": "1860852603"},
    {"platform": "JD", "shopId": "16407613"},
    {"platform": "PDD", "shopId": "518523437"},
    {"platform": "PDD", "shopId": "367593373"},
    {"platform": "PDD", "shopId": "290465239"},
    {"platform": "PDD", "shopId": "301652084"},
    {"platform": "PDD", "shopId": "145263957"},
    {"platform": "PDD", "shopId": "109517259"},
    {"platform": "PDD", "shopId": "557235528"},
    {"platform": "PDD", "shopId": "137931645"},
    {"platform": "PDD", "shopId": "468486925"},
    {"platform": "PDD", "shopId": "118128602"},
    {"platform": "PDD", "shopId": "991090319"},
    {"platform": "PDD", "shopId": "374142150"},
    {"platform": "PDD", "shopId": "386309343"},
    {"platform": "PDD", "shopId": "376250889"},
    {"platform": "PDD", "shopId": "325107835"},
    {"platform": "PDD", "shopId": "628421237"},
    {"platform": "PDD", "shopId": "209398523"},
    {"platform": "PDD", "shopId": "528255874"},
    {"platform": "PDD", "shopId": "866200569"},
    {"platform": "PDD", "shopId": "233862685"},
    {"platform": "PDD", "shopId": "734231448"},
    {"platform": "DY", "shopId": "198547092"},
    {"platform": "DY", "shopId": "186767178"},
    {"platform": "DY", "shopId": "128989560"},
    {"platform": "DY", "shopId": "12298803"},
    {"platform": "DY", "shopId": "54172187"},
    {"platform": "KS", "shopId": "2573480785"},
    {"platform": "XHS", "shopId": "62c52f41c0ace30001e0b3d8"},
    {"platform": "WXSPH", "shopId": "wx14851f5eb47b8327"},
    {"platform": "WPHGYS", "shopId": "696515"},
)


def report_scope(shops=SHOP_LIST) -> str:
    """返回“多店铺全量”的范围键；同一店铺集合始终得到同一个值。"""

    normalized = json.dumps(
        [[item["platform"], str(item["shopId"])] for item in shops],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return f"all_shops:{digest}"


SCOPE_KEY = report_scope()
