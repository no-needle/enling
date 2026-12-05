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
- **防错**：多 SKU 直接失败；品牌无 text 失败；探针 pid 硬兜底仅
  ``catId=121414004`` 时生效，避免其它类目误写护翼/产品类型。

相关知识点
----------
- 短标题 10–15 汉字：``CHK_BASIC_LENGTH_*_BYTE``
- 品牌 ``p-20000``：``{value, text}``
- 正式成功包 jsonBody = global 字段 ∪ formValues（见 ``merge_submit_json_body``）
"""

from __future__ import annotations

# copy：深拷贝页上 formValues，避免改脏 schema 缓存。
import copy

# json：详情 detailParam / templateContent 要再套一层 JSON 字符串。
import json

# logging：缺省/匹配失败时标明联调默认。
import logging

# time：groupId 时间戳、毫秒。
import time

# typing：结构。
from typing import Any

from .category_page import PublishError
from .feishu_map import strip_attr_star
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

_DESC_WIDTH = 620
_SPLIT_HEIGHT = 1240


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
    if len(skus) > 1:
        raise PublishError(
            f"form_build 收到 {len(skus)} 个 SKU；多规格尚未实现，拒绝只吃首行"
        )
    first_sku = skus[0] if isinstance(skus[0], dict) else {}
    if not isinstance(first_sku, dict):
        raise PublishError("form_build 规格行不是对象")
    price = first_sku.get("price")
    quantity = first_sku.get("quantity")
    # 一口价必须为可解析正数；0 视为无效（天猫侧也过不了）
    try:
        price_num = float(price)
    except (TypeError, ValueError):
        raise PublishError("form_build 一口价无效") from None
    if price_num <= 0:
        raise PublishError("form_build 一口价必须大于 0")
    price = price if isinstance(price, (int, float)) else price_num
    if quantity in (None, ""):
        quantity = 1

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
    fv["price"] = price
    fv["quantity"] = quantity
    outer = str(first_sku.get("outer_id") or "").strip()
    if outer:
        fv["outerId"] = outer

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
            label = strip_attr_star(str(name))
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
        "desc_opt": (commit or {}).get("opt") if isinstance(commit, dict) else None,
        "desc_height": (commit or {}).get("detailHeight")
        if isinstance(commit, dict)
        else None,
        "desc_changed": (commit or {}).get("changed")
        if isinstance(commit, dict)
        else None,
    }
