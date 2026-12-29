"""天猫上架模块。根据类目表单映射主图、详情图、SKU 和移动端素材。"""

from __future__ import annotations

from typing import Any  # 标注来自平台的动态字段。
from pathlib import Path  # 在设备本地定位素材和会话。
import json  # 仅序列化 SKU 字段结构用于排查。
import re  # 解析图片序号和字段名称。
from .base import (
    AutoPublishError,
    logger,
)
from .inputs import (
    _flag,
)


def _publish_detail_paths(payload, task_params, workdir, *, download_media):
    """接收明确的详情图片路径，也可复用飞书单图下载器逐张获取详情附件。"""
    from applications.tmall_publish.src.feishu_map import download_main_image

    paths = payload.get("detail_image_paths") or task_params.get("detail_image_paths") or []
    if not isinstance(paths, list) or any(not isinstance(path, str) or not path.strip() for path in paths):
        raise AutoPublishError("detail_image_paths 必须为列表，且每个路径均为非空字符串")
    attachments = task_params.get("详情图") or task_params.get("素材详情图") or []
    if paths or not attachments:
        return paths
    if not download_media or not isinstance(attachments, list):
        raise AutoPublishError("详情图需要有效附件或 detail_image_paths")
    # 每张附件用独立目录，避免同名图片覆盖后导致素材错配。
    return [
        str(download_main_image({"素材主图": [attachment]}, workdir=workdir / f"detail-{index}"))
        for index, attachment in enumerate(attachments)
    ]


def _image_order(path):
    # 偶数段是文字，奇数段是数字。相同序号用原文件名打破并列，保证顺序稳定。
    parts = re.split(r"([0-9]+)", path.name.casefold())
    return tuple(int(part) if index % 2 else part for index, part in enumerate(parts)), path.name


# 电脑主图 / 白底导购位：禁止当成 3:4 手机图写入。
_MOBILE_IMAGE_RESERVED_FIELDS = frozenset(
    {"mainImagesGroup", "guideImageGroup", "images", "descRepublicOfSell"}
)
# 字段名启发式：跨类目常见 threeToFourImages / verticalImage 等，不绑死单一 catId。
_MOBILE_IMAGE_NAME_HINTS = (
    "threetofour",
    "three_to_four",
    "3to4",
    "3_to_4",
    "verticalimage",
    "mobileimage",
    "phoneimage",
    "wirelessimage",
)


def _upload_image_refs(images):
    """上传结果 → 提交用 {url,pix,name} 列表。"""
    refs = []
    for img in images:
        if not isinstance(img, dict):
            continue
        refs.append({key: img[key] for key in ("url", "pix", "name") if key in img})
    return refs


def _looks_like_image_ref(item: Any) -> bool:
    return isinstance(item, dict) and (
        "url" in item or "pix" in item or "name" in item
    )


def _mobile_field_name_score(name: str) -> int:
    """名称命中手机/3:4 启发式时给分；越高越优先。"""
    low = str(name or "").strip().lower().replace("-", "").replace("_", "")
    if not low or name in _MOBILE_IMAGE_RESERVED_FIELDS:
        return 0
    score = 0
    if low == "threetofourimages":
        score += 100
    if "threetofour" in low:
        score += 50
    if "3to4" in low or "3_4" in str(name or "").lower():
        score += 40
    for hint in _MOBILE_IMAGE_NAME_HINTS:
        compact = hint.replace("_", "")
        if compact and compact in low:
            score += 20
            break
    return score


def _infer_mobile_value_shape(field: str, value: Any, *, known: bool = False) -> str | None:
    """推断写入形态：``list``（如 threeToFourImages）或 ``dict_images``（套 images）。

    ``known=True`` 表示字段已在 ``__fields__`` / 组件里确认存在；初值常缺省
    （不在 formValues），仍按字段名推断形态。
    """
    if isinstance(value, list):
        if not value or all(
            _looks_like_image_ref(item) or item in ("", None)
            for item in value
        ):
            return "list"
        return None
    if isinstance(value, dict) and isinstance(value.get("images"), list):
        return "dict_images"
    # schema 里常为 null / 缺键：仅按字段名推断（抓包类目多为顶层 list）。
    if value in (None, "", {}) or (known and value is None):
        score = _mobile_field_name_score(field)
        if score <= 0 and not known:
            return None
        # 名称像 Group 且非 threeToFour* 时倾向对象.images；其余默认 list。
        if "group" in field.lower() and "threetofour" not in field.lower():
            return "dict_images"
        return "list"
    return None


def _schema_components(schema) -> dict[str, Any]:
    """publish.htm 的 ``components``（字段名 → 控件配置）。"""
    window_json = schema.get("window_json") if isinstance(schema, dict) else None
    if not isinstance(window_json, dict):
        return {}
    components = window_json.get("components")
    return components if isinstance(components, dict) else {}


def _log_publish_sku_schema(logger, schema, cat_id):
    """将发布页的 SKU 配置摘要写入调度后台的任务运行日志。"""
    columns = {}

    def visit(node):
        if isinstance(node, list):
            for child in node:
                visit(child)
        elif isinstance(node, dict):
            name = node.get("name")
            if isinstance(name, str) and (
                name.startswith("skuParam_") or node.get("label") == "规格类型"
                or name == "p-20017"
            ):
                source = node.get("dataSource")
                options = source if isinstance(source, list) else []
                columns.setdefault(name, []).append({
                    "label": node.get("label"),
                    "uiType": node.get("uiType"),
                    "required": node.get("required"),
                    "structItems": [
                        {key: part.get(key) for key in ("name", "label", "uiType", "required", "isUnit")}
                        for part in (node.get("structItems") or [])
                        if isinstance(part, dict)
                    ],
                    "async": bool(node.get("async") or node.get("skuParamAsync")),
                    "optionCount": len(options),
                    "options": [
                        {key: option[key] for key in ("text", "value", "disabled")
                         if isinstance(option.get(key), (str, int, float, bool))}
                        for option in options[:20] if isinstance(option, dict)
                    ],
                })
            for key, child in node.items():
                if key not in {"formValues", "global", "request"}:
                    visit(child)

    # 只记录字段元数据和候选项，避免将表单初值、请求头或异步 URL 写入后台。
    visit(schema.get("window_json"))
    logger.info("步骤:天猫接口 schema endpoint=publish.htm catId=%s sku=%s",
                cat_id, json.dumps(columns, ensure_ascii=False))


def _apply_sku_package_spec(schema, form, category_path):
    """看护垫按片数销售时，从当前发布页选项填入逐行 SKU 规格类型。"""
    if not category_path or category_path[-1] != "看护垫/一次性床垫":
        return

    def iter_spec_fields(node):
        if isinstance(node, dict):
            name = node.get("name")
            if isinstance(name, str) and node.get("label") == "规格类型":
                yield name, node
            children = (child for key, child in node.items()
                        if key not in {"formValues", "global", "request"})
        elif isinstance(node, list):
            children = node
        else:
            return
        for child in children:
            yield from iter_spec_fields(child)

    # SKU 按 skuParam_<属性名> 单独提交。优先使用 SKU 列的选项。
    # 发布页只公开同 PID 的商品属性时，从该属性解析平台选项 ID。
    window = schema.get("window_json") or {}
    columns = list(iter_spec_fields(window))
    sku_fields = list(dict.fromkeys(name for name, _ in columns if name.startswith("skuParam_p-")))
    if len(sku_fields) > 1:
        raise AutoPublishError("发布页返回多个 SKU「规格类型」字段，无法确定提交字段")
    field = sku_fields[0] if sku_fields else "skuParam_p-122276080"
    # SKU 列可能只声明控件，候选项在同 PID 的商品属性中。按顺序查找有效选项，
    # 避免空 SKU 列屏蔽同页的选项，也避免复用其他类目的选项编号。
    # 18 号设备发布页日志显示，同一选项 ID 在不同类目显示为「包装规格」或
    # 「小包装/规格」。仅匹配当前页提供的候选，并保留其原始文案和值类型。
    option = next(
        (item for key in (field, field.removeprefix("skuParam_"))
         for name, column in columns if name == key
         for item in (column.get("dataSource") or [])
         if isinstance(item, dict) and str(item.get("value")) == "23585536770"
         and item.get("text") and not item.get("disabled")),
        None,
    )
    for row in form.get("sku") or []:
        props = row.get("props") or []
        name = str(props[0].get("text") or "").strip() if props else ""
        if not name.endswith("片") or not name[:-1].strip().isdecimal() or row.get(field):
            continue
        # 10片、20片等表示包装内片数，对应「包装规格」。选项 ID 由类目配置提供。
        if option is None:
            raise AutoPublishError(f"SKU「{name}」的规格类型缺少可用的「包装规格」选项")
        row[field] = {"text": option["text"], "value": option["value"]}


def _component_mobile_bonus(comp: Any) -> int:
    """组件 props 出现 3:4 / simplyImages 等时加分（不依赖 formValues 初值）。"""
    if not isinstance(comp, dict):
        return 0
    props = comp.get("props") if isinstance(comp.get("props"), dict) else comp
    if not isinstance(props, dict):
        return 0
    bonus = 0
    ui_type = str(props.get("uiType") or props.get("type") or "").lower()
    if ui_type in {"simplyimages", "images", "imagegroup"}:
        bonus += 10
    rule = props.get("rule") if isinstance(props.get("rule"), dict) else {}
    upload = (
        props.get("uploadConfig")
        if isinstance(props.get("uploadConfig"), dict)
        else {}
    )
    ratio = str(
        rule.get("ratio")
        or upload.get("aspectRatio")
        or props.get("aspectRatio")
        or ""
    ).replace("：", ":").strip()
    if ratio in {"3:4", "3/4"}:
        bonus += 80
    label = str(props.get("label") or props.get("title") or "")
    low_label = label.lower().replace("：", ":")
    if "3:4" in low_label or "3比4" in label or "手机" in label:
        bonus += 40
    return bonus


def _iter_mobile_field_candidates(schema) -> list[str]:
    """汇总可能的手机图字段名：formValues ∪ __fields__ ∪ components。"""
    names: list[str] = []
    seen: set[str] = set()

    def _add(name: Any) -> None:
        text = str(name or "").strip()
        if not text or text in seen or text in _MOBILE_IMAGE_RESERVED_FIELDS:
            return
        seen.add(text)
        names.append(text)

    form_values = schema.get("form_values") or {}
    if isinstance(form_values, dict):
        for key in form_values:
            _add(key)
    fields = schema.get("fields") or []
    if isinstance(fields, (list, tuple, set)):
        for item in fields:
            if isinstance(item, dict):
                _add(item.get("name") or item.get("id") or item.get("field"))
            else:
                _add(item)
    for key, comp in _schema_components(schema).items():
        _add(key)
        if isinstance(comp, dict):
            props = comp.get("props") if isinstance(comp.get("props"), dict) else {}
            _add(props.get("name") if isinstance(props, dict) else None)
    return names


def _resolve_mobile_image_slot(schema, payload):
    """从发布 schema 解析手机 3:4 图写入目标（通用，不绑单一商品/类目）。

    优先 ``payload.mobile_image_field``；否则在 ``form_values`` / ``__fields__`` /
    ``components`` 里按字段名与 3:4 组件属性挑选（如 ``threeToFourImages``）。
    注意：该类目字段常只在 ``__fields__``，初始 ``formValues`` 没有键。
    返回 ``(field, shape, template)``；无线图位则 ``None``。
    """
    form_values = schema.get("form_values") or {}
    if not isinstance(form_values, dict):
        form_values = {}
    components = _schema_components(schema)
    explicit = str(payload.get("mobile_image_field") or "").strip()
    if explicit:
        if explicit in _MOBILE_IMAGE_RESERVED_FIELDS:
            raise AutoPublishError(
                f"mobile_image_field={explicit} 是电脑主图/白底字段，不能用于手机 3:4 图"
            )
        known = (
            explicit in form_values
            or explicit in (schema.get("fields") or [])
            or explicit in components
        )
        shape = _infer_mobile_value_shape(
            explicit, form_values.get(explicit), known=known
        )
        if not shape:
            raise AutoPublishError(
                f"mobile_image_field={explicit} 在发布表单中无法识别为图片列表"
                "（支持顶层 list，或含 images 的对象）"
            )
        return explicit, shape, form_values.get(explicit)

    ranked: list[tuple[int, str, str, Any]] = []
    for key in _iter_mobile_field_candidates(schema):
        name_score = _mobile_field_name_score(key)
        comp_bonus = _component_mobile_bonus(components.get(key))
        score = name_score + comp_bonus
        if score <= 0:
            continue
        # 仅靠弱 uiType 加分、名字完全不像手机图时跳过，避免误伤其它图位。
        if name_score <= 0 and comp_bonus < 80:
            continue
        value = form_values.get(key)
        shape = _infer_mobile_value_shape(key, value, known=True)
        if not shape:
            continue
        ranked.append((score, key, shape, value))
    if not ranked:
        return None
    ranked.sort(key=lambda row: (-row[0], row[1]))
    top_score = ranked[0][0]
    tops = [row for row in ranked if row[0] == top_score]
    if len(tops) > 1:
        names = "、".join(row[1] for row in tops)
        raise AutoPublishError(
            f"发布表单存在多个手机 3:4 图候选字段（{names}），"
            "请在任务中设置唯一的 mobile_image_field"
        )
    _score, field, shape, template = tops[0]
    return field, shape, template


# 天猫电脑主图 / 手机 3:4（threeToFourImages）站点常见上限；对齐影刀 process55[:5]。
MAX_TMALL_MAIN_IMAGES = 5


def _limit_publish_images(paths, *, limit: int = MAX_TMALL_MAIN_IMAGES, label: str = "主图"):
    """截断到类目允许张数；超限只保留排序后的前 N 张并打日志。"""
    items = list(paths or [])
    if len(items) <= limit:
        return items
    logger.warning(
        "步骤:%s超过上限 %s 张，截断为前 %s 张（原 %s 张，对齐影刀 process55）",
        label,
        limit,
        limit,
        len(items),
    )
    return items[:limit]


def _apply_mobile_images(form_values, *, field: str, shape: str, template: Any, images):
    """按探测到的形态写入手机 3:4 图，兼容 list / dict.images。"""
    # 写入前再截一次，防止上游漏截导致 CHK_IMAGE_MAX_ITEMS。
    refs = _upload_image_refs(_limit_publish_images(images, label="手机主图"))
    if shape == "list":
        form_values[field] = refs
        return
    if shape == "dict_images":
        base = dict(template) if isinstance(template, dict) else {}
        form_values[field] = {**base, "images": refs}
        return
    raise AutoPublishError(f"不支持的手机图写入形态: {shape}")


def _publish_asset_paths(payload, task_params, workdir):
    """复用影刀目录约定和仓库现有的飞书压缩包处理。"""
    # 素材表由共享商品配置解析，避免向当前进程注入其他平台环境。
    from domains.product.assets import (
        AssetError, prepare_product_assets, resolve_material_zip_attachment,
    )
    from applications.tmall_publish.src.feishu_map import download_main_image

    download_media = _flag(payload, "download_media", True)
    roots = {
        "main": "电脑端主图-其他素材",
        "mobile": "手机端主图-其他素材",
        "detail": "详情页切片-其他素材",
        "white": "白底图",
    }
    paths = {}
    for slot in roots:
        supplied = payload.get(f"{slot}_image_paths") or task_params.get(f"{slot}_image_paths") or []
        if not isinstance(supplied, list) or any(not isinstance(path, str) or not path.strip() for path in supplied):
            raise AutoPublishError(f"{slot}_image_paths 必须是图片路径列表")
        paths[slot] = supplied

    paths["spec"] = []
    source = dict(task_params)
    source["素材附件"] = source.get("素材附件") or source.get("素材压缩包") or source.get("素材")
    if download_media and any(source.get(key) for key in ("选择素材", "其他图片", "素材附件")):
        try:
            attachment, _ = resolve_material_zip_attachment(source)
            # 下载到任务独有目录，并固定归档名，防止附件文件名越出该目录。
            archive_source = {}
            archive_source["素材附件"] = [{**attachment, "name": "material.zip"}]
            root = prepare_product_assets(archive_source, work_dir=workdir / "archive")
        except (AssetError, OSError) as exc:
            # 必须带上底层原因：缺 DOUDIAN_FEISHU_* / 飞书权限 / 非 zip / 文件锁等，
            # 否则调度日志只剩笼统句，无法区分 VPN 与配置问题。
            raise AutoPublishError(
                f"下载或解压天猫素材包失败：{exc}"
            ) from exc
        for slot, folder in roots.items():
            if not paths[slot]:
                paths[slot] = [
                    str(path) for path in sorted((root / folder).glob("*"), key=_image_order)
                    if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
                ]
        paths["spec"] = [
            path for path in sorted((root / "规格图").rglob("*"), key=_image_order)
            if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
        ]

    if not paths["main"]:
        if not download_media:
            raise AutoPublishError("关闭素材下载时需要提供 main_image_paths")
        if any(source.get(key) for key in ("选择素材", "其他图片", "素材附件")):
            raise AutoPublishError("素材包电脑主图目录缺少图片")
        paths["main"] = [str(download_main_image(
            {"素材主图": source.get("素材主图")}, workdir=workdir / "main",
        ))]
    if not paths["detail"]:
        paths["detail"] = _publish_detail_paths(payload, task_params, workdir, download_media=download_media)
    if download_media and any(source.get(key) for key in ("选择素材", "其他图片", "素材附件")):
        # 详情使用独立图位上传，第一张取本次实际采用的电脑主图。
        cover = paths["main"][0]
        paths["detail"] = [cover, *(path for path in paths["detail"] if path != cover)]
    return paths


def _resolve_sku_image_paths(payload, task_params, skus, archive_images, workdir):
    """按规格展示名关联图片，避免按列表顺序绑错规格。"""
    from applications.tmall_publish.src.feishu_map import download_main_image

    names = [sku["name"].strip() for sku in skus]
    explicit = payload.get("sku_image_paths") or task_params.get("sku_image_paths")
    product_images = task_params.get("规格图") or {}
    if isinstance(product_images, list):
        named = {}
        for attachment in product_images:
            if not isinstance(attachment, dict) or not attachment.get("name"):
                raise AutoPublishError("飞书规格图附件缺少文件名，无法匹配规格")
            name = Path(attachment["name"]).stem.strip()
            if name in named and name in names:
                raise AutoPublishError(f"规格「{name}」匹配到多张同名图片")
            named[name] = attachment
        product_images = {name: value for name, value in named.items() if name in names}
    if not isinstance(product_images, dict) or (explicit is not None and not isinstance(explicit, dict)):
        raise AutoPublishError("sku_image_paths 必须按规格名称映射图片路径")
    if explicit and any(name not in names for name in explicit):
        raise AutoPublishError("sku_image_paths 包含未选中或不存在的规格")

    by_name = {}
    for path in archive_images:
        by_name.setdefault(path.stem.strip(), []).append(path)
    unused_count = sum(len(paths) for name, paths in by_name.items() if name not in names)
    if unused_count:
        logger.info("步骤:忽略与当前上架规格不匹配的素材包规格图 count=%s", unused_count)
    output = {}
    for index, sku in enumerate(skus):
        name = names[index]
        raw = sku.get("raw") or {}
        source = (explicit or {}).get(name) or raw.get("_spec_path") or raw.get("规格图") or raw.get("规格图片") or product_images.get(name)
        if not source and by_name.get(name):
            matches = by_name[name]
            if len(matches) != 1:
                raise AutoPublishError(f"规格「{name}」在素材包内有多张同名图片")
            source = str(matches[0])
        if not source:
            continue
        if names.count(name) != 1:
            raise AutoPublishError(f"规格名称「{name}」重复，无法安全绑定图片")
        if isinstance(source, str):
            output[name] = source
            continue
        attachments = source if isinstance(source, list) else [source]
        if not _flag(payload, "download_media", True) or len(attachments) != 1:
            raise AutoPublishError(f"规格「{name}」需要一张飞书图片附件或本地路径")
        output[name] = str(download_main_image(
            {"素材主图": attachments}, workdir=workdir / f"sku-{index}",
        ))
    return output


def _bind_uploaded_sku_images(form_values, images):
    """按发布页 1655.js 的图片控件格式填写规格选项与对应 SKU 行。"""
    if not images:
        return
    props = form_values.get("customSaleProp") or []
    if len(props) != 1:
        raise AutoPublishError("规格图绑定当前只支持单层自定义规格")
    items = {item["text"]: item for item in props[0]["items"]}
    rows = {row["props"][0]["text"]: row for row in form_values.get("sku") or []}
    for name, image in images.items():
        if name not in items or name not in rows or not image.get("url"):
            raise AutoPublishError(f"规格「{name}」缺少可绑定的表单项或上传结果")
        # 平台规格选项用 img/pix，独立 SKU 图片列则用 skuPicture 数组。
        item = items[name]
        row = rows[name]
        item.update(img=image["url"], pix=image.get("pix") or "")
        row["props"][0].update(img=item["img"], pix=item["pix"])
        row["skuPicture"] = [
            {key: image[key] for key in ("url", "pix", "name", "fileId") if key in image}
        ]


def _validate_publish_image_ratio(paths, *, width_ratio, height_ratio, label):
    """读取真实像素尺寸，按整数交叉相乘校验比例，避免扩展名或浮点误差。"""
    import cv2  # imdecode 解析图片，返回的 shape 含宽高。
    import numpy as np  # fromfile 读取中文路径，供 OpenCV 解码。

    for index, path in enumerate(paths, start=1):
        try:
            data = np.fromfile(path, dtype=np.uint8)
            image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
        except (OSError, cv2.error):
            image = None
        if image is None:
            raise AutoPublishError(f"{label}第 {index} 张无法读取")
        height, width = image.shape[:2]
        if width * height_ratio != height * width_ratio:
            raise AutoPublishError(f"{label}第 {index} 张为 {width}×{height}，需要 {width_ratio}:{height_ratio}")
