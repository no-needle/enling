# -*- coding: utf-8 -*-
"""运费模板：模板名 → ``cost_template_id``。

两个接口，各有用途
------------------
1. **店铺模板列表**（首选）：``POST /express_inf/cost_template/get_list``
   这才是「商品发布页运费模板下拉框」的数据源。实测「哇爱-旗舰店」返回
   1 条自定义模板「哇爱_运费模版」（``costTemplateId=789839532265103``）。

   .. code-block:: json

       {"goodsCatIdInfo": {"catId1":15356,"catId2":15358,"catId3":15381,
                           "catId4":0,"goodsId":0},
        "sourceKey": "BAPP_MMS_GOODS_PUBLISH",
        "showSimpleList": true, "pageSize": 2000,
        "goodsOptionSet": [117,54,9,13],
        "needReturnCurrentCostTemplate": 1}

   各参数实测作用（2026-12-05 逐个改参数对比）：

   ==========================  ==========================================
   ``sourceKey``               **必填**，``BAPP_MMS_GOODS_PUBLISH``（商品发布
                               场景）。传别的值直接「非法参数」
   ``showSimpleList``          **必须 true**。传 false 会返回 0 条（走的是
                               另一个分支，要求额外参数）
   ``pageSize``                分页大小，2000 等于一次拉全
   ``goodsCatIdInfo``          商品的四级类目 + goodsId。服务端用它筛「这个
                               类目可用的模板」；店铺模板少时看不出区别
   ``costTemplateId``          当前选中的模板 id，配合下面那个参数回传完整规则
   ``goodsOptionSet``          商品特殊选项（如液体/带电），同样用于筛模板，
                               模板少的店铺改它没反应
   ``needReturnCurrentCostTemplate``  1 = 额外返回当前模板的完整规则
   ==========================  ==========================================

   **注意**：这些「上下文参数」是前端从商品表单直接带过来的，我们按抓包
   原样传即可；不要因为「看起来没用」就删掉——换个模板多的店铺就有区别了。

2. **平台标准模板**（兜底）：``POST /express_inf/cost_template/get_platform_template``
   只回拼多多预设的 8~9 条（内地包邮/西藏/新疆/偏远…），不含店铺自建模板。

3. **写死表**（最后兜底）：:data:`COST_TEMPLATE_IDS`，接口全挂时用。

依赖
----
- ``logging``：命中兜底值或在线查询失败时留痕。
- ``typing``：client 只做鸭子类型标注，避免为它引入 pdd.client 的循环 import。
"""

from __future__ import annotations

# logging：命中兜底值或在线查询失败时留痕。
import logging

# typing：client 只做鸭子类型标注，避免为它引入 pdd.client 的循环 import。
from typing import Any

__all__ = [
    "COST_TEMPLATE_IDS",
    "COST_TEMPLATE_LIST_PATH",
    "COST_TEMPLATE_PATH",
    "DEFAULT_COST_TEMPLATE_ID",
    "fetch_cost_templates",
    "fetch_shop_cost_templates",
    "resolve_cost_template_id",
]

logger = logging.getLogger(__name__)

# 店铺模板列表（商品发布页下拉框的数据源）。
COST_TEMPLATE_LIST_PATH = "/express_inf/cost_template/get_list"

# 平台预设模板列表。
COST_TEMPLATE_PATH = "/express_inf/cost_template/get_platform_template"

# 抓包里那一单用的 id（另一个店铺的自定义模板，仅作最后兜底）。
DEFAULT_COST_TEMPLATE_ID = 634918673581049

# 商品发布场景的来源标识（get_list 必填，传错报「非法参数」）。
GOODS_PUBLISH_SOURCE_KEY = "BAPP_MMS_GOODS_PUBLISH"

# 平台标准模板（2026-12-05 实测「哇爱-旗舰店」返回值），接口挂时兜底。
PLATFORM_TEMPLATES: dict[str, int] = {
    "内地包邮默认模板": 303351846671360,
    "西藏包邮模板": 303335572770816,
    "新疆包邮模板": 303351846666240,
    "新疆西藏包邮模板": 303335572772864,
    "新疆西藏两件包邮默认模板": 451511038512128,
    "新疆西藏不配送默认模板": 488887749181440,
    "新疆西藏收费默认模板": 544142245494784,
    "偏远按重收费默认模板": 562833943169024,
    "偏远按件收费默认模板": 571070406990848,
}

# 店铺名 → {模板名 → id}：**未在接口里查到的店铺专用配置写这里**。
# 键名按飞书「销售店铺」原样写（含全角括号），匹配前会做归一化。
COST_TEMPLATE_IDS: dict[str, dict[str, int]] = {
    # 这个店铺的模板已经能从 get_list 拿到（哇爱_运费模版 789839532265103），
    # 这里只留兜底；新店铺如果接口查不到，把 id 补进来。
    "*": {},
}


def _normalize(text: str) -> str:
    """模板名归一：**抹掉所有括号**、空白与「运费模板」前缀，只留文字。

    运营在飞书里写的可能是 ``运费模板【小宋】``、``包邮(除偏远地区以外)``、
    ``包邮【除偏远地区以外】``——括号全半角、方圆混用都很常见，后台里又是
    另一套写法。与其在括号形状上做映射，不如直接去掉：名字里真正有辨识度的
    是文字部分，括号只起分隔作用。
    """
    value = str(text or "").strip()
    for ch in ("（", "）", "【", "】", "(", ")", "[", "]", " ", "\u3000", "\t"):
        value = value.replace(ch, "")
    if value.startswith("运费模板"):
        value = value[len("运费模板"):]
    return value


def fetch_shop_cost_templates(
    client: Any,
    *,
    cat_ids: list[int] | None = None,
    goods_id: int = 0,
    current_id: int = 0,
) -> list[dict[str, Any]]:
    """调 ``get_list`` 拿**店铺**的运费模板（含自建模板），返回 list。

    这才是商品发布页下拉框的数据源，比平台模板接口准。

    :param cat_ids: 四级类目 ``[catId1, catId2, catId3, catId4]``。服务端用它
        筛「这个类目可用的模板」；店铺模板少时传不传结果一样，但模板多的
        店铺会差，所以照抓包带上。
    :param goods_id: 编辑已有商品时带上，新建传 0。
    :param current_id: 当前选中的模板 id，配合 ``needReturnCurrentCostTemplate``
        回传它的完整规则；不知道就传 0。
    """
    cats = list(cat_ids or []) + [0, 0, 0, 0]
    body = {
        "goodsCatIdInfo": {
            "catId1": int(cats[0]),
            "catId2": int(cats[1]),
            "catId3": int(cats[2]),
            "catId4": int(cats[3]),
            "goodsId": int(goods_id or 0),
        },
        "costTemplateId": int(current_id or 0),
        "sourceKey": GOODS_PUBLISH_SOURCE_KEY,
        # 必须 true：传 false 服务端走另一个分支，返回 0 条（实测）。
        "showSimpleList": True,
        "pageSize": 2000,
        # 商品特殊选项（液体/带电等），前端从商品表单直接带过来，原样传。
        "goodsOptionSet": [117, 54, 9, 13],
        "needReturnCurrentCostTemplate": 1,
    }
    try:
        data = client.api_post(COST_TEMPLATE_LIST_PATH, json_body=body)
    except Exception as exc:  # noqa: BLE001 — 接口异常按「查不到」处理
        logger.warning("步骤:店铺运费模板列表失败 %s: %s", type(exc).__name__, exc)
        return []
    result = (data or {}).get("result") if isinstance(data, dict) else None
    items = (result or {}).get("list") if isinstance(result, dict) else None
    return [it for it in (items or []) if isinstance(it, dict)]


def fetch_cost_templates(
    client: Any,
    *,
    request_scene: str = "goodsPublish",
    source_key: str = "MMS_GOODS",
) -> list[dict[str, Any]]:
    """调**平台**模板列表接口，返回 ``[{costTemplateId, costTemplateName, ...}]``。

    ``requestScene`` 用 ``costTemplate`` / ``goodsPublishManage`` 能多拿到
    「偏远按重收费默认模板」那条（``goodsPublish`` 只回 8 条）。
    只回拼多多预设模板，不含店铺自建模板——店铺模板用 :func:`fetch_shop_cost_templates`。

    接口失败一律返回空列表（不抛），调用方自然落到写死表——运费模板配错的
    代价只是包邮规则不对，不该让整条上架失败。
    """
    try:
        data = client.api_post(
            COST_TEMPLATE_PATH,
            json_body={
                "sourceKey": source_key,
                "requestScene": request_scene,
                "platformTemplateType": list(range(1, 12)),
            },
        )
    except Exception as exc:  # noqa: BLE001 — 接口异常按「查不到」处理
        logger.warning("步骤:运费模板列表接口失败 %s: %s", type(exc).__name__, exc)
        return []
    result = (data or {}).get("result") if isinstance(data, dict) else None
    items = (result or {}).get("list") if isinstance(result, dict) else None
    return [it for it in (items or []) if isinstance(it, dict)]


def _match(name: str, candidates: dict[str, int]) -> int | None:
    """在 ``{模板名: id}`` 里做归一化后的匹配（相等优先，再做互相包含）。"""
    wanted = _normalize(name)
    if not wanted:
        return None
    normalized = {_normalize(k): v for k, v in candidates.items()}
    if wanted in normalized:
        return int(normalized[wanted])
    for key, value in normalized.items():
        if key and (key in wanted or wanted in key) and value:
            return int(value)
    return None


def resolve_cost_template_id(
    name: str | None,
    *,
    shop: str | None = None,
    client: Any | None = None,
    cat_ids: list[int] | None = None,
    goods_id: int = 0,
    fallback: int | None = None,
) -> int:
    """按模板名查 ``cost_template_id``：店铺模板 → 平台模板 → 写死表 → 兜底。

    :param name: ``task_param`` 里的 ``运费模版``（名称，不是 id）。
    :param shop: 店铺名，用于匹配写死表。
    :param client: 传了才会调接口（要登录态）。
    :param cat_ids: 四级类目，传给 ``get_list`` 做模板筛选。
    :param goods_id: 编辑已有商品时带上。
    :param fallback: 自定义兜底；不给就用 :data:`DEFAULT_COST_TEMPLATE_ID`。
    """
    default_id = int(fallback or DEFAULT_COST_TEMPLATE_ID)
    wanted = _normalize(name or "")
    shop_key = str(shop or "").strip()
    if not wanted:
        logger.info("步骤:运费模板名为空，直接用兜底 id=%s", default_id)
        return default_id

    # ① 店铺模板列表（最准：商品发布页下拉框的数据源）
    if client is not None:
        items = fetch_shop_cost_templates(client, cat_ids=cat_ids, goods_id=goods_id)
        if items:
            online = {
                str(it.get("costTemplateName") or ""): int(it.get("costTemplateId") or 0)
                for it in items
                if it.get("enable", True)
            }
            hit = _match(name, online)
            if hit:
                logger.info(
                    "步骤:运费模板 %s -> id=%s（店铺模板 %d 条）", name, hit, len(items)
                )
                return hit
            logger.info(
                "步骤:店铺模板里没有 %s（现有：%s），转平台模板",
                name,
                " / ".join(online) or "空",
            )

        # ② 平台预设模板
        for scene in ("goodsPublish", "costTemplate"):
            items = fetch_cost_templates(client, request_scene=scene)
            if not items:
                continue
            online = {
                str(it.get("costTemplateName") or ""): int(it.get("costTemplateId") or 0)
                for it in items
                if it.get("enable", True)
            }
            hit = _match(name, online)
            if hit:
                logger.info(
                    "步骤:运费模板 %s -> id=%s（平台模板 scene=%s 共 %d 条）",
                    name, hit, scene, len(items),
                )
                return hit

    # ③ 写死表：店铺专属 → "*" 兜底 → 平台标准模板表
    for table in (
        COST_TEMPLATE_IDS.get(shop_key) or {},
        COST_TEMPLATE_IDS.get("*") or {},
        PLATFORM_TEMPLATES,
    ):
        hit = _match(name, table)
        if hit:
            logger.info("步骤:运费模板 %s -> id=%s（写死表 shop=%s）", name, hit, shop_key or "-")
            return hit

    logger.warning(
        "步骤:运费模板未配置 shop=%s 模板=%s，用兜底 id=%s",
        shop_key or "-",
        name,
        default_id,
    )
    return default_id
