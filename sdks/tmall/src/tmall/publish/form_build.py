# -*- coding: utf-8 -*-
"""按 schema + 飞书映射结果组装 ``formValues``（仓库草稿验收包）。

设计取舍
--------
- 对齐影刀 process54/57/58/62/53：标题、主图、属性、规格价库、物流、上架时间。
- **本轮默认** ``shelfTime.type=2``（放入仓库），不点正式上架。
- 标题形态对齐实抓成功包：``tmTitle`` → ``{"title": ["…"]}``（纯字符串会 CHK_BASIC_REQUIRED）。
- 详情：实抓成功包在 ``descRepublicOfSell.descPageCommitParam`` 带
  ``detailParam`` + ``templateContent``（图文模块）；缺则 CHECK 报详情为空。
  本轮用已上传 CDN 图拼最小 lite 详情，不调旺铺 GetToken。
- **防错**：品牌无 text 失败；探针 pid 硬兜底仅 ``catId=121414004`` 时生效。
- **多规格**：对齐实抓 ``customSaleProp``（``custom_-1`` / 商品规格）+ ``sku[]``；
  ``saleProp`` 置空对象。叶子负 ``value`` 由文案稳定哈希生成，保证同批
  ``props`` 与 ``items`` 一致（无需先打 UI 编辑规格）。

相关知识点
----------
- 短标题 10–15 汉字：``CHK_BASIC_LENGTH_*_BYTE``
- 品牌 ``p-20000``：``{value, text}``
- 正式成功包 jsonBody = global 字段 ∪ formValues（见 ``merge_submit_json_body``）
- 多 SKU：``skuQuality`` 优先取飞书 SKU 分类，旧模板缺列时首行 ``mainSku``，其余 ``multipleMainSku``；
  顶层 ``price``=最低价，``quantity``=库存合计
"""

from __future__ import annotations

# copy：深拷贝页上 formValues，避免改脏 schema 缓存。
import copy

# hashlib：自定义规格叶子 value 稳定哈希（负整数，对齐前端临时 id）。
import hashlib

# json：详情 detailParam / templateContent 要再套一层 JSON 字符串。
import json

# logging：缺省/匹配失败时标明联调默认。
import logging

# time：groupId 时间戳、毫秒。
import time

# typing：结构。
from typing import Any

from .category_page import PublishError
from .schema import strip_star

__all__ = [
    "build_form_values",
    "match_prop_option",
    "merge_submit_json_body",
    "dump_form_sample",
]

logger = logging.getLogger(__name__)

# 已知品牌名 → 页上品牌 value（探活填过 129665155 / 哇爱）。
# 未知品牌只写 text，由站点校验；不猜 value，避免错绑。
_BRAND_VALUE_FALLBACK = {
    "哇爱": 129665155,
}

# 探针类目：仅此类目允许 ``_apply_probe_fallbacks`` 硬写 pid。
_PROBE_CAT_ID = "121414004"

# 自定义销售属性维度名（实抓「商品规格」单层：name/value 均为 custom_-1）。
_CUSTOM_SALE_PROP_NAME = "custom_-1"
_CUSTOM_SALE_PROP_TEXT = "商品规格"

_DESC_WIDTH = 620
_SPLIT_HEIGHT = 1240


def _custom_sale_prop_value(text: str) -> int:
    """叶子展示名 → 负整数 value。

    实抓里前端给的是临时负 id；提交只要 ``customSaleProp.items`` 与
    ``sku.props`` 同源即可。用文案 md5 前 31bit 取负，同文案跨重试稳定。
    """
    digest = hashlib.md5(str(text or "").encode("utf-8")).hexdigest()
    # 取 31bit 正数再取负，避开 0 / 正数（站点自定义叶子用负 value）。
    n = int(digest[:8], 16) & 0x7FFFFFFF
    return -n if n else -1


def _fmt_sku_price(price: Any) -> str:
    """SKU 行价格写成实抓常见两位小数字符串。"""
    try:
        num = float(price)
    except (TypeError, ValueError):
        return str(price)
    return f"{num:.2f}"


def _fmt_sku_stock(qty: Any) -> str:
    """SKU 行库存写成整数字符串。"""
    try:
        return str(int(float(qty)))
    except (TypeError, ValueError):
        return str(qty if qty not in (None, "") else 0)


def _build_custom_sale_prop_and_skus(
    skus: list[dict[str, Any]],
    *,
    cat_id: str = "",
    item_id: str = "",
    brand_id: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Any, Any]:
    """飞书 skus → (customSaleProp, sku[], 顶层一口价, 顶层总库存)。

    对齐 2026-12-07 产妇卫生巾多规格成功提交包。
    """
    if not skus:
        raise PublishError("form_build 缺少有效规格 skus")
    items: list[dict[str, Any]] = []
    sku_rows: list[dict[str, Any]] = []
    prices: list[float] = []
    stocks: list[float] = []

    for idx, sku in enumerate(skus):
        if not isinstance(sku, dict):
            raise PublishError(f"form_build 第 {idx + 1} 个规格行不是对象")
        text = str(sku.get("name") or "").strip() or f"规格{idx + 1}"
        value = _custom_sale_prop_value(text)
        price = sku.get("price")
        quantity = sku.get("quantity")
        if quantity in (None, ""):
            quantity = 1
        try:
            price_num = float(price)
        except (TypeError, ValueError):
            raise PublishError(f"form_build 规格「{text}」一口价无效") from None
        if price_num <= 0:
            raise PublishError(f"form_build 规格「{text}」一口价必须大于 0")
        try:
            qty_num = float(quantity)
        except (TypeError, ValueError):
            raise PublishError(f"form_build 规格「{text}」库存无效") from None
        if qty_num < 0:
            raise PublishError(f"form_build 规格「{text}」库存不能为负")

        items.append({"text": text, "value": value})
        prices.append(price_num)
        stocks.append(qty_num)

        # 飞书显式分类优先，旧模板整列为空时才兼容历史多盒规则。
        raw = sku.get("raw") or {}
        kind = str(raw.get("SKU分类") or raw.get("sku分类") or sku.get("skuQuality") or "").strip()
        if not kind and any((r.get("raw") or {}).get("SKU分类") for r in skus):
            raise PublishError(f"规格「{text}」缺少 SKU 分类")
        kind = kind or ("单品" if idx == 0 else "套餐")
        code = {"单品": "mainSku", "套餐": "multipleMainSku", "mainSku": "mainSku",
                "multipleMainSku": "multipleMainSku"}.get(kind)
        if not code:
            raise PublishError(f"规格「{text}」的 SKU 分类不受支持")
        quality = {"text": "单品" if code == "mainSku" else "套餐", "value": code}
        # 条码是标识符，按文本保留前导零。
        barcode = str(raw.get("条形码") or raw.get("商品条码") or raw.get("skuBarcode") or sku.get("skuBarcode") or "").strip()
        outer = str(sku.get("outer_id") or "").strip()
        sale_prop_key = f"{_CUSTOM_SALE_PROP_NAME}-{value}"
        row: dict[str, Any] = {
            "cspuId": None,
            "action": {"selected": True},
            "skuStatus": 1,
            "skuStock": _fmt_sku_stock(quantity),
            "status": None,
            "skuSizeMapping": None,
            "disabled": None,
            "skuForeignPrice": None,
            "skuPrice": _fmt_sku_price(price),
            "belongSpuId": None,
            "skuCurrencyCode": None,
            "skuMicPriceRule": None,
            "skuId": None,
            "skuQuality": quality,
            **({"skuBarcode": barcode} if barcode else {}),
            "skuMaterialParamControl": None,
            "skuMaterialImage": None,
            "skuOuterId": outer,
            "sourceSkuId": None,
            "props": [
                {
                    "name": _CUSTOM_SALE_PROP_NAME,
                    "text": text,
                    "value": value,
                }
            ],
            "salePropKey": sale_prop_key,
            "errorInfo": {},
            "suggestionInfo": {},
            "readonlyFields": [],
            "_originalIndex": idx,
        }
        sku_rows.append(row)

    brand_q = ""
    if brand_id not in (None, ""):
        brand_q = f"&brandId={brand_id}"
    async_url = (
        f"/tmall/asyncOpt.htm?optType=salePropValueChangeAsync"
        f"&catId={cat_id or ''}&itemId={item_id or ''}{brand_q}"
        f"&requiredKey=keyProp"
    )
    custom_sale_prop = [
        {
            "name": _CUSTOM_SALE_PROP_NAME,
            "value": _CUSTOM_SALE_PROP_NAME,
            "text": _CUSTOM_SALE_PROP_TEXT,
            "uiType": "skuUniqueTitle",
            "showUploadImage": True,
            "maxPropItems": 1,
            "maxValueItems": 1000,
            "maxValueLength": 128,
            "uploadConfig": {
                "mediaLocalUpload": False,
                "mediaType": "newSucaiSelector",
                "maxUpload": "20MB",
                "picMaxSize": "20MB",
            },
            "items": items,
            "asyncOverlay": {"url": async_url, "method": "post"},
            "itemMessage": {},
        }
    ]
    # 顶层一口价取最低价；总库存为各叶子合计（对齐实抓）。
    top_price = min(prices) if prices else None
    top_qty = int(sum(stocks)) if stocks else 0
    return custom_sale_prop, sku_rows, top_price, top_qty


# 飞书属性模版里常混入非页面属性的管理字段，写入会撞错 label（如「规格」）。
_ATTR_SKIP_LABELS = {
    "属性模版名称",
    "渠道类目",
    "销售渠道",
    "产品简称__",
    "自动编号",
    "品牌",  # 品牌走 keyProp p-20000，勿再写进其它同名控件
}


def _prop_enum_source(prop_meta: dict[str, Any]) -> list[Any] | None:
    """取出属性控件的 dataSource / options；无则 None。"""
    raw = prop_meta.get("raw") if isinstance(prop_meta, dict) else None
    raw = raw if isinstance(raw, dict) else prop_meta
    if not isinstance(raw, dict):
        return None
    for key in ("dataSource", "options", "enums"):
        if isinstance(raw.get(key), list):
            return raw.get(key)
        props = raw.get("props") if isinstance(raw.get("props"), dict) else {}
        if isinstance(props.get(key), list):
            return props.get(key)
    return None


def _is_enum_option(val: Any) -> bool:
    """已对齐成站点选项形态（含 value 的 dict，或此类 list）。"""
    if isinstance(val, dict) and "value" in val:
        return True
    if isinstance(val, list) and val:
        return all(_is_enum_option(x) for x in val)
    return False


def match_prop_option(
    prop_meta: dict[str, Any],
    want: Any,
) -> Any:
    """把飞书属性值对齐到 dataSource 选项（value+text）。

    有枚举却对不上时返回 ``None``（调用方应跳过，避免 CHK_CATPROP_CPV_NOT_ENUM）。
    无枚举的自由文本控件仍原样返回。
    """
    if want is None or want == "":
        return want
    if isinstance(want, dict) and ("value" in want or "text" in want):
        # 已是选项形态；若无 value 但有 text，再尝试对齐。
        if "value" in want:
            return want
        want = want.get("text")
    if isinstance(want, list):
        # 关联记录对象 → 取 text 再匹配
        if want and isinstance(want[0], dict) and (
            "text" in want[0] or "record_ids" in want[0]
        ):
            texts = [
                str(x.get("text") or "").strip()
                for x in want
                if isinstance(x, dict) and str(x.get("text") or "").strip()
            ]
            if len(texts) == 1:
                return match_prop_option(prop_meta, texts[0])
            if texts:
                resolved = [match_prop_option(prop_meta, t) for t in texts]
                if any(r is None for r in resolved):
                    return None
                return resolved
        resolved = [match_prop_option(prop_meta, x) for x in want]
        if any(r is None for r in resolved):
            return None
        return resolved

    source = _prop_enum_source(prop_meta if isinstance(prop_meta, dict) else {})
    text_want = str(want).strip()
    if not isinstance(source, list) or not source:
        return want
    if not text_want:
        return None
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
    # 有枚举却对不上：返回 None 让调用方跳过
    return None


def _index_props(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """label → {block, id, meta}。"""
    index: dict[str, dict[str, Any]] = {}
    for block in ("keyProp", "bindProp", "itemProp"):
        for row in schema.get(block) or []:
            if not isinstance(row, dict):
                continue
            label = strip_star(str(row.get("label") or ""))
            pid = str(row.get("id") or "").strip()
            if not label or not pid:
                continue
            if not pid.startswith("p-"):
                pid = f"p-{pid}"
            index[label] = {"block": block, "id": pid, "meta": row}
    return index


def _ensure_prop_maps(fv: dict[str, Any]) -> None:
    for key in ("keyProp", "bindProp", "itemProp"):
        if not isinstance(fv.get(key), dict):
            fv[key] = {}


def _parse_pix(pix: str) -> tuple[int, int]:
    text = str(pix or "").lower().replace("*", "x")
    if "x" not in text:
        return 1200, 1200
    left, _, right = text.partition("x")
    try:
        return max(1, int(left)), max(1, int(right))
    except ValueError:
        return 1200, 1200


def _scaled_height(pix: str, *, width: int = _DESC_WIDTH) -> int:
    w, h = _parse_pix(pix)
    return max(1, int(round(width * h / w)))


def _build_desc_republic(
    schema: dict[str, Any],
    images: list[dict[str, Any]],
) -> dict[str, Any]:
    """用 CDN 图拼最小 lite 详情，对齐实抓 ``descRepublicOfSell``。

    不调用 GetToken / commit_item_description；把图文模块直接写进
    ``detailParam`` + ``templateContent``（成功上架包同形）。
    """
    if not images:
        raise PublishError("详情拼装需要至少一张图")

    base = copy.deepcopy(
        (schema.get("form_values") or {}).get("descRepublicOfSell") or {}
    )
    if not isinstance(base, dict):
        base = {}
    g = schema.get("global") or {}
    models = schema.get("models") or {}
    full_g = models.get("global") if isinstance(models, dict) else {}
    if not isinstance(full_g, dict):
        full_g = {}

    item_id = g.get("id") or g.get("itemId") or full_g.get("id") or 0
    user_id = (
        (base.get("descPageCommitParam") or {}).get("userId")
        or (base.get("descPageRenderParam") or {}).get("userId")
        or full_g.get("userId")
        or 0
    )
    cat_id = g.get("catId") or schema.get("cat_id") or 0
    now = int(time.time() * 1000)

    detail_params: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    total_h = 0
    for idx, image in enumerate(images):
        url = str(image.get("url") or "").strip()
        if not url:
            continue
        pix = str(image.get("pix") or "1200x1200")
        ow, oh = _parse_pix(pix)
        height = _scaled_height(pix)
        total_h += height
        size = int(image.get("size") or 0)
        file_id = image.get("fileId")
        try:
            pic_id = int(file_id) if file_id not in (None, "") else -1
        except (TypeError, ValueError):
            pic_id = -1
        gid = f"group{now + idx}{abs(pic_id) if pic_id > 0 else idx}"
        cid = f"component{now + idx}{abs(pic_id) if pic_id > 0 else idx}"
        detail_params.append(
            {
                "groupId": gid,
                "width": _DESC_WIDTH,
                "size": size,
                "imageUrls": [url],
                "splitHeight": _SPLIT_HEIGHT,
                "height": height,
                "originImg": True,
                "imageIds": [-1],
            }
        )
        groups.append(
            {
                "type": "group",
                "hide": False,
                "bizCode": 0,
                "propertyPanelVisible": True,
                "level": 1,
                "boxStyle": {
                    "background-color": "#ffffff",
                    "width": _DESC_WIDTH,
                    "height": height,
                },
                "position": "middle",
                "groupName": "模块",
                "scenario": "wde",
                "components": [
                    {
                        "type": "component",
                        "level": 2,
                        "sellerEditable": True,
                        "boxStyle": {
                            "rotate": 0,
                            "z-index": 0,
                            "top": 0,
                            "left": 0,
                            "width": _DESC_WIDTH,
                            "height": height,
                            "background-image": url,
                        },
                        "componentName": "图片组件",
                        "clipType": "rect",
                        "imgStyle": {
                            "top": 0,
                            "left": 0,
                            "width": _DESC_WIDTH,
                            "height": height,
                        },
                        "picMeta": {
                            "width": ow,
                            "height": oh,
                            "size": size,
                            "id": pic_id if pic_id > 0 else now + idx,
                        },
                        "isEdit": False,
                        "componentType": "pic",
                        "componentId": cid,
                        "groupId": gid,
                        "selected": False,
                    }
                ],
                "groupId": gid,
                "id": gid,
                "bizName": "图文模块",
            }
        )

    if not detail_params:
        raise PublishError("详情拼装未得到有效图片 URL")

    commit = dict(base.get("descPageCommitParam") or {})
    commit.update(
        {
            "opt": 2,
            "clientType": 1,
            "bizSource": "sell",
            "userId": user_id,
            "itemId": item_id,
            "templateId": commit.get("templateId") or 0,
            "version": commit.get("version") or 0,
            "freeTry": 0,
            "needServerComposite": False,
            "batchPut": False,
            "detailHeight": total_h,
            "params": "params",
            "maxHeight": 100000,
            "articleId": 0,
            "newItem": True,
            "fliggyItem": False,
            "bsellerBack2OldVersion": False,
            "sell": False,
            "smart": False,
            "changed": True,
            "detailParam": json.dumps(
                {"params": detail_params}, ensure_ascii=False
            ),
            "templateContent": json.dumps(
                {"groups": groups, "sellergroups": []}, ensure_ascii=False
            ),
            "catId": int(cat_id) if str(cat_id).isdigit() else cat_id,
            "descDomain": "//g.alicdn.com",
            "descVersion": "2.0.9",
            "bseller": True,
            "editType": "lite",
        }
    )

    render = dict(base.get("descPageRenderParam") or {})
    render.update(
        {
            "userId": user_id,
            "itemId": item_id,
            "templateId": render.get("templateId") or 0,
            "clientType": 1,
            "catId": int(cat_id) if str(cat_id).isdigit() else cat_id,
            "bizSource": "sell",
            "descDomain": "//g.alicdn.com",
            "descVersion": "2.0.9",
            "newItem": True,
            "smart": False,
            "bseller": True,
        }
    )

    out = dict(base)
    out["descPageCommitParam"] = commit
    out["descPageRenderParam"] = render
    if "descPageRenderModel" not in out and isinstance(
        base.get("descPageRenderModel"), dict
    ):
        out["descPageRenderModel"] = base["descPageRenderModel"]
    return out


def merge_submit_json_body(
    schema: dict[str, Any],
    form_values: dict[str, Any],
) -> dict[str, Any]:
    """对齐实抓成功包：jsonBody = models.global ∪ formValues。

    formValues 覆盖同名键；并补 ``icmp_global``（global 快照）。
    """
    models = schema.get("models") or {}
    full_g = models.get("global") if isinstance(models, dict) else None
    merged: dict[str, Any] = {}
    if isinstance(full_g, dict):
        merged.update(copy.deepcopy(full_g))
    else:
        g = schema.get("global") or {}
        if isinstance(g, dict):
            merged.update(copy.deepcopy(g))
    merged.update(copy.deepcopy(form_values))
    # 成功包带 icmp_global；用合并前的 global 快照，避免循环引用 form。
    if isinstance(full_g, dict):
        merged["icmp_global"] = copy.deepcopy(full_g)
    return merged


def build_form_values(
    schema: dict[str, Any],
    mapped: dict[str, Any],
    *,
    image: dict[str, Any],
    detail_images: list[dict[str, Any]] | None = None,
    brand_value: int | None = None,
    shelf_to_warehouse: bool = True,
) -> dict[str, Any]:
    """生成可提交的 ``formValues``。

    ``image``：主图（upload_* 返回）。
    ``detail_images``：详情图列表；缺省用主图拼最小详情。
    ``shelf_to_warehouse``：True → ``shelfTime.type=2``（仓库）；False → type=0。
    """
    base = copy.deepcopy(schema.get("form_values") or {})
    if not isinstance(base, dict):
        base = {}
    title = str(mapped.get("title") or "").strip()
    if not title:
        raise PublishError("form_build 缺少标题")
    shopping = str(mapped.get("shopping_title") or title).strip()
    brand = str(mapped.get("brand") or "").strip()
    if not brand:
        raise PublishError("form_build 缺少品牌（禁止静默默认哇爱）")
    skus = mapped.get("skus") or []
    if not isinstance(skus, list) or not skus:
        raise PublishError("form_build 缺少规格 skus")

    img = {
        "url": image.get("url"),
        "name": image.get("name") or "main.jpg",
        "size": image.get("size") or 0,
        "pix": image.get("pix") or "",
        "fileId": image.get("fileId"),
    }
    if not img["url"]:
        raise PublishError("form_build 缺少主图 url")

    fv = base
    shopping_fit = _fit_shopping_title(shopping)
    # 实抓成功：title / shopping_title 均为 {title: [str]}
    fv["title"] = {"title": [title]}
    fv["shopping_title"] = {"title": [shopping_fit]}

    _ensure_prop_maps(fv)
    bval = brand_value
    if bval is None:
        bval = _BRAND_VALUE_FALLBACK.get(brand)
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

    # 多/单规格统一走 customSaleProp + sku[]（对齐实抓「商品规格」）。
    g = schema.get("global") if isinstance(schema.get("global"), dict) else {}
    cat_id = str(g.get("catId") or schema.get("cat_id") or "").strip()
    item_id = str(g.get("id") or schema.get("item_id") or "").strip()
    brand_id = (fv.get("keyProp") or {}).get("p-20000", {})
    brand_id = brand_id.get("value") if isinstance(brand_id, dict) else None
    custom_sale, sku_rows, top_price, top_qty = _build_custom_sale_prop_and_skus(
        [x for x in skus if isinstance(x, dict)],
        cat_id=cat_id,
        item_id=item_id,
        brand_id=brand_id,
    )
    fv["saleProp"] = {}
    fv["customSaleProp"] = custom_sale
    fv["sku"] = sku_rows
    fv["price"] = top_price
    fv["quantity"] = top_qty
    # 单叶子时仍可写顶层 outerId（兼容旧读法）；多叶子只留在各 skuOuterId。
    if len(sku_rows) == 1:
        outer = str(sku_rows[0].get("skuOuterId") or "").strip()
        if outer:
            fv["outerId"] = outer
    else:
        fv.pop("outerId", None)

    # AI 选类预填常见附属键（货号/规格名）；有则写入。
    link_no = str(
        mapped.get("link_no")
        or (mapped.get("raw") or {}).get("链接编号")
        or ""
    ).strip()
    if link_no:
        fv["keyProp"]["p-20000~1"] = link_no
    fv["keyProp"].setdefault("p-20000~2", "正常规格")

    prop_index = _index_props(schema)
    attrs = mapped.get("attrs") or {}
    if isinstance(attrs, dict):
        for name, value in attrs.items():
            label = strip_star(str(name))
            if label in _ATTR_SKIP_LABELS:
                continue
            hit = prop_index.get(label)
            if not hit:
                logger.info("属性「%s」未在 schema label 中匹配，跳过", label)
                continue
            block = hit["block"]
            pid = hit["id"]
            matched = match_prop_option(hit["meta"], value)
            if matched is None:
                logger.warning(
                    "属性「%s」值无法对齐枚举 dataSource，跳过（防 CHK_CATPROP_CPV_NOT_ENUM）",
                    label,
                )
                continue
            # 有枚举的控件必须写成选项形态
            source = _prop_enum_source(hit["meta"])
            if source and not _is_enum_option(matched):
                logger.warning(
                    "属性「%s」未解析出 value，跳过写入", label
                )
                continue
            fv.setdefault(block, {})
            fv[block][pid] = matched

    # 探针类目才允许按中文属性名硬写固定 pid；其它类目只靠 schema label 匹配。
    cat_id = str(
        (schema.get("global") or {}).get("catId") or schema.get("cat_id") or ""
    ).strip()
    if cat_id == _PROBE_CAT_ID:
        _apply_probe_fallbacks(fv, attrs if isinstance(attrs, dict) else {})

    main_images = [img]
    extra_mains = mapped.get("main_images") or []
    if isinstance(extra_mains, list):
        for item in extra_mains:
            if isinstance(item, dict) and item.get("url"):
                main_images.append(
                    {
                        "url": item.get("url"),
                        "name": item.get("name") or "main.jpg",
                        "size": item.get("size") or 0,
                        "pix": item.get("pix") or "",
                        "fileId": item.get("fileId"),
                    }
                )
    # 主图位最多 5 张（站点常见上限）
    main_images = main_images[:5]
    fv["images"] = [
        {"url": x["url"], "pix": x.get("pix") or "", "name": x.get("name") or "main.jpg"}
        for x in main_images
    ]
    fv["mainImagesGroup"] = {"images": list(fv["images"])}

    # 透明素材图（白底）：实抓必填 guideImageGroup.whiteBgImage；无专用图则用主图顶。
    white = None
    for cand in (
        mapped.get("white_bg_image"),
        *((mapped.get("white_bg_images") or []) if isinstance(mapped.get("white_bg_images"), list) else []),
    ):
        if isinstance(cand, dict) and cand.get("url"):
            white = {
                "url": cand["url"],
                "pix": cand.get("pix") or img.get("pix") or "",
                "name": cand.get("name") or "white.jpg",
            }
            break
    if white is None:
        white = {
            "url": img["url"],
            "pix": img.get("pix") or "",
            "name": img.get("name") or "white.jpg",
        }
        logger.info("透明素材图：飞书未给专用白底，联调用主图顶上")
    guide = fv.get("guideImageGroup") if isinstance(fv.get("guideImageGroup"), dict) else {}
    guide = dict(guide)
    guide["whiteBgImage"] = [white]
    fv["guideImageGroup"] = guide

    desc_imgs = list(detail_images) if detail_images else list(main_images)
    fv["descRepublicOfSell"] = _build_desc_republic(schema, desc_imgs)

    fv["productConfirm"] = [{"value": "1"}]
    if shelf_to_warehouse:
        # 仓库草稿：type=2（正式成功包是 type=0）
        fv["shelfTime"] = {"type": 2, "shelfTime": None}
    else:
        fv["shelfTime"] = {"type": 0, "shelfTime": None}
    fv["tmDeliveryTime"] = {"type": "0", "value": None, "setBySku": False}

    if not isinstance(fv.get("tmExtractWay"), dict):
        fv["tmExtractWay"] = {
            "etc": None,
            "logistics": {
                "value": "1",
                "buyer": {"value": "1", "template": {"value": "52799572370"}},
            },
            "value": ["2"],
        }
    freight_name = str(mapped.get("freight_name") or "").strip()
    if freight_name:
        logger.info("运费模版名（飞书）=%s；优先沿用页默认 template id", freight_name)

    return fv


def _fit_shopping_title(
    text: str,
    *,
    min_chars: int = 10,
    max_chars: int = 15,
) -> str:
    """短标题夹到站点区间：不能少于 10 汉字、不能超过 15 汉字。"""
    s = str(text or "").strip()
    if len(s) > max_chars:
        s = s[:max_chars]
    if len(s) < min_chars:
        s = (s + ("商品" * min_chars))[:min_chars]
    return s


def _apply_probe_fallbacks(fv: dict[str, Any], attrs: dict[str, Any]) -> None:
    """本色刀纸（121414004）打星 pid 硬兜底。

    仅在调用方已确认 catId 为探针类目时调用；pid 不可挪到其它类目。
    只写入已是 ``{value,text}`` 形态的值，避免把飞书自由文本硬塞进枚举位。
    """

    def _option_ready(val: Any) -> bool:
        if isinstance(val, dict) and "value" in val:
            return True
        if isinstance(val, list) and val:
            return all(isinstance(x, dict) and "value" in x for x in val)
        return False

    wings = attrs.get("是否有护翼")
    if _option_ready(wings):
        fv.setdefault("bindProp", {})
        fv["bindProp"].setdefault("p-1951808", wings)
    ptype = attrs.get("产品类型")
    if _option_ready(ptype):
        fv.setdefault("itemProp", {})
        fv["itemProp"].setdefault("p-576146739", ptype)
    scene = attrs.get("适用场景")
    if _option_ready(scene):
        fv.setdefault("itemProp", {})
        fv["itemProp"].setdefault("p-576148035", scene)


def dump_form_sample(fv: dict[str, Any]) -> dict[str, Any]:
    """日志用摘要，避免整包刷屏。"""
    desc = fv.get("descRepublicOfSell") if isinstance(fv.get("descRepublicOfSell"), dict) else {}
    commit = desc.get("descPageCommitParam") if isinstance(desc, dict) else {}
    custom = fv.get("customSaleProp") if isinstance(fv.get("customSaleProp"), list) else []
    custom0 = custom[0] if custom and isinstance(custom[0], dict) else {}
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
        "sku_n": len(fv.get("sku") or []) if isinstance(fv.get("sku"), list) else None,
        "custom_sale_items": len(custom0.get("items") or [])
        if isinstance(custom0.get("items"), list)
        else None,
        "shelfTime": fv.get("shelfTime"),
        "tmDeliveryTime": fv.get("tmDeliveryTime"),
        "desc_opt": (commit or {}).get("opt") if isinstance(commit, dict) else None,
        "desc_height": (commit or {}).get("detailHeight")
        if isinstance(commit, dict)
        else None,
        "desc_changed": (commit or {}).get("changed")
        if isinstance(commit, dict)
        else None,
    }
