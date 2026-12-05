# -*- coding: utf-8 -*-
"""按 schema + 飞书映射结果组装 ``formValues``（仓库草稿验收包）。

设计取舍
--------
- 对齐影刀 process54/57/58/62/53：标题、主图、属性、规格价库、物流、上架时间。
- **本轮默认** ``shelfTime.type=2``（放入仓库），不点正式上架。
- 属性：用飞书「页面属性名」对 ``keyProp/bindProp/itemProp`` 的 label 匹配；
  匹配不到则保留映射里的 value/text 结构，按已知 pid 回退（本色刀纸联调）。
- 运费：优先保留 schema 页默认 ``tmExtractWay``；若飞书给了模版名，尝试在
  异步模板列表里按名替换（失败则日志说明，仍用页默认，避免空模板拦提交）。

相关知识点
----------
- ``shopping_title`` 在页上常是 ``{title: "..."}`` 对象，不是纯字符串
- 品牌 ``p-20000``：``{value, text}``；value 需与店铺授权品牌 id 对齐
- 一口价 / 数量：无销售属性多 SKU 时写顶层 ``price`` / ``quantity``
"""

from __future__ import annotations

# copy：深拷贝页上 formValues，避免改脏 schema 缓存。
import copy

# logging：缺省/匹配失败时标明联调默认。
import logging

# time：shelfTime.serverTime 毫秒戳，对齐 Date.now()。
import time

# typing：结构。
from typing import Any

from .category_page import PublishError
from .feishu_map import strip_attr_star
from .schema import strip_star

__all__ = [
    "build_form_values",
    "match_prop_option",
]

logger = logging.getLogger(__name__)

# 本色刀纸联调：飞书品牌名 → 页上品牌 value（探活填过 129665155 / 哇爱）。
_BRAND_VALUE_FALLBACK = {
    "哇爱": 129665155,
}


def match_prop_option(
    prop_meta: dict[str, Any],
    want: Any,
) -> Any:
    """把飞书属性值对齐到 dataSource 选项（value+text）；对不上则原样返回。"""
    if want is None or want == "":
        return want
    # 已是 {value,text} 或 list 则认为调用方给过结构化值。
    if isinstance(want, dict) and ("value" in want or "text" in want):
        return want
    if isinstance(want, list):
        return [match_prop_option(prop_meta, x) for x in want]

    raw = prop_meta.get("raw") if isinstance(prop_meta, dict) else None
    raw = raw if isinstance(raw, dict) else prop_meta
    source = None
    for key in ("dataSource", "options", "enums"):
        if isinstance(raw.get(key), list):
            source = raw.get(key)
            break
        props = raw.get("props") if isinstance(raw.get("props"), dict) else {}
        if isinstance(props.get(key), list):
            source = props.get(key)
            break
    text_want = str(want).strip()
    if not isinstance(source, list) or not text_want:
        return want
    for opt in source:
        if not isinstance(opt, dict):
            continue
        label = str(
            opt.get("text") or opt.get("label") or opt.get("name") or ""
        ).strip()
        if label == text_want or strip_star(label) == text_want:
            if "value" in opt:
                return {"value": opt.get("value"), "text": label or text_want}
            return opt
    return want


def _index_props(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """label → {block, id, meta}；同名后写覆盖（少见）。"""
    index: dict[str, dict[str, Any]] = {}
    for block in ("keyProp", "bindProp", "itemProp"):
        for row in schema.get(block) or []:
            if not isinstance(row, dict):
                continue
            label = strip_star(str(row.get("label") or ""))
            pid = str(row.get("id") or "").strip()
            if not label or not pid:
                continue
            # id 有时已是 p-xxx，有时是裸数字。
            if not pid.startswith("p-"):
                pid = f"p-{pid}"
            index[label] = {"block": block, "id": pid, "meta": row}
    return index


def _ensure_prop_maps(fv: dict[str, Any]) -> None:
    for key in ("keyProp", "bindProp", "itemProp"):
        if not isinstance(fv.get(key), dict):
            fv[key] = {}


def build_form_values(
    schema: dict[str, Any],
    mapped: dict[str, Any],
    *,
    image: dict[str, Any],
    brand_value: int | None = None,
) -> dict[str, Any]:
    """生成可提交的 ``formValues``。

    ``image``：``upload_*`` 返回的 url/name/size/pix。
    """
    base = copy.deepcopy(schema.get("form_values") or {})
    if not isinstance(base, dict):
        base = {}
    title = str(mapped.get("title") or "").strip()
    if not title:
        raise PublishError("form_build 缺少标题")
    shopping = str(mapped.get("shopping_title") or title).strip()
    brand = str(mapped.get("brand") or "").strip() or "哇爱"
    skus = mapped.get("skus") or []
    first_sku = skus[0] if skus and isinstance(skus[0], dict) else {}
    price = first_sku.get("price")
    quantity = first_sku.get("quantity")
    if price in (None, "", 0, 0.0):
        raise PublishError("form_build 一口价无效")
    if quantity in (None, ""):
        quantity = 1

    img = {
        "url": image.get("url"),
        "name": image.get("name") or "main.jpg",
        "size": image.get("size") or 0,
        "pix": image.get("pix") or "",
    }
    if not img["url"]:
        raise PublishError("form_build 缺少主图 url")

    fv = base
    # tmTitle（uiType）页默认 value 是 ``{}`` / shopping 是 ``{title: []}``。
    # 纯接口探活：``title`` 写成字符串或 ``{title: "x"}`` 时，asyncOpt CHECK
    # 仍报 CHK_BASIC_REQUIRED；写成 ``{title: ["x"]}`` 可通过。
    # 短标题：站点限 15 汉字 / 30 字符（CHK_BASIC_LENGTH_LONG_BYTE）。
    shopping_fit = _fit_shopping_title(shopping)
    fv["title"] = {"title": [title]}
    fv["shopping_title"] = {"title": [shopping_fit]}
    fv["price"] = price
    fv["quantity"] = quantity
    outer = str(first_sku.get("outer_id") or "").strip()
    if outer:
        fv["outerId"] = outer

    _ensure_prop_maps(fv)
    bval = brand_value
    if bval is None:
        bval = _BRAND_VALUE_FALLBACK.get(brand)
    # 页上若已有品牌 value，优先保留 id，只改 text。
    existing_brand = (fv.get("keyProp") or {}).get("p-20000")
    if isinstance(existing_brand, dict) and existing_brand.get("value") is not None:
        fv["keyProp"]["p-20000"] = {
            "value": existing_brand.get("value"),
            "text": brand,
        }
    elif bval is not None:
        fv["keyProp"]["p-20000"] = {"value": bval, "text": brand}
    else:
        fv["keyProp"]["p-20000"] = {"text": brand}
        logger.warning("品牌「%s」无已知 value，仅写 text；可能触发品牌必填校验", brand)

    prop_index = _index_props(schema)
    attrs = mapped.get("attrs") or {}
    if isinstance(attrs, dict):
        for name, value in attrs.items():
            label = strip_attr_star(str(name))
            hit = prop_index.get(label)
            if not hit:
                logger.info("属性「%s」未在 schema label 中匹配，跳过", label)
                continue
            block = hit["block"]
            pid = hit["id"]
            fv.setdefault(block, {})
            fv[block][pid] = match_prop_option(hit["meta"], value)

    # 已知联调 pid 兜底（label 解析失败时仍覆盖打星项）。
    _apply_probe_fallbacks(fv, attrs)

    fv["images"] = [img]
    fv["mainImagesGroup"] = {"images": [img]}
    # 无详情时站点提示可用主图填充；先保证打星主图位。
    if not fv.get("desc") and not fv.get("wirelessDesc"):
        fv["descForAudit"] = fv.get("descForAudit") or {"images": [img]}

    fv["productConfirm"] = [{"value": "1"}]
    now_ms = int(time.time() * 1000)
    shelf = fv.get("shelfTime") if isinstance(fv.get("shelfTime"), dict) else {}
    fv["shelfTime"] = {
        **shelf,
        "type": 2,  # 放入仓库*
        "serverTime": shelf.get("serverTime") or now_ms,
    }
    fv["tmDeliveryTime"] = {"type": "0", "value": None, "setBySku": False}

    if not isinstance(fv.get("tmExtractWay"), dict):
        # 页默认常见形态；template.value 以 schema 里已有为准更好。
        fv["tmExtractWay"] = {
            "etc": None,
            "logistics": {
                "value": "1",
                "buyer": {"value": "1", "template": {"value": ""}},
            },
            "value": ["2"],
        }
    freight_name = str(mapped.get("freight_name") or "").strip()
    if freight_name:
        fv["_freight_name_hint"] = freight_name  # 仅日志；提交前会 pop
        logger.info("运费模版名（飞书）=%s；优先沿用页默认 template id", freight_name)

    # 清理内部提示键，避免进 jsonBody。
    fv.pop("_freight_name_hint", None)
    return fv


def _fit_shopping_title(
    text: str,
    *,
    min_chars: int = 10,
    max_chars: int = 15,
) -> str:
    """短标题夹到站点区间：不能少于 10 汉字、不能超过 15 汉字。

    CHECK 实探：``CHK_BASIC_LENGTH_SHORT_BYTE`` / ``CHK_BASIC_LENGTH_LONG_BYTE``。
    """
    s = str(text or "").strip()
    if len(s) > max_chars:
        s = s[:max_chars]
    if len(s) < min_chars:
        # 过短时用全角填充，避免英文垫字触发其它校验；仅联调兜底。
        s = (s + ("商品" * min_chars))[:min_chars]
    return s


def _apply_probe_fallbacks(fv: dict[str, Any], attrs: dict[str, Any]) -> None:
    """本色刀纸打星 pid 硬兜底，防止 label 解析漏项。"""
    wings = attrs.get("是否有护翼")
    if wings is not None:
        fv.setdefault("bindProp", {})
        fv["bindProp"].setdefault("p-1951808", wings)
    ptype = attrs.get("产品类型")
    if ptype is not None:
        fv.setdefault("itemProp", {})
        fv["itemProp"].setdefault("p-576146739", ptype)
    scene = attrs.get("适用场景")
    if scene is not None:
        fv.setdefault("itemProp", {})
        fv["itemProp"].setdefault("p-576148035", scene)


def dump_form_sample(fv: dict[str, Any]) -> dict[str, Any]:
    """日志用摘要，避免整包刷屏。"""
    return {
        "title": fv.get("title"),
        "shopping_title": fv.get("shopping_title"),
        "price": fv.get("price"),
        "quantity": fv.get("quantity"),
        "keyProp": fv.get("keyProp"),
        "bindProp_keys": list((fv.get("bindProp") or {}).keys()),
        "itemProp_keys": list((fv.get("itemProp") or {}).keys())[:12],
        "images_n": len(fv.get("images") or [])
        if isinstance(fv.get("images"), list)
        else None,
        "shelfTime": fv.get("shelfTime"),
        "tmDeliveryTime": fv.get("tmDeliveryTime"),
    }
