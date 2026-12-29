"""本应用的规格图绑定校验和发货时效选择，提交前失败不触发平台写入。"""

from __future__ import annotations

from pathlib import Path  # 按素材目录核对规格图片与模板行。
from typing import Any  # 飞书规格值可能是数字或文本。

from .feishu_product import (
    DEFAULT_FOLDERS, build_skus_from_product, list_images, list_unsupported_images, normalize_asset_name,
)


def _web_picture_rows(product, root):
    """网页按首维挂图，同一颜色下的不同尺码可以使用一张同名图片。"""
    folder = root / (product.get("folders") or {}).get("spec", DEFAULT_FOLDERS["spec"])
    files = list_images(folder)
    template = product.get("规格模板_list") or {}
    rows = product.get("skus") or build_skus_from_product(product, folder)
    first = {}
    prepared = []
    for sku in rows:
        axes = sku.get("specs") or {}
        leaf = template.get(sku["name"], {}) if isinstance(template, dict) else {}
        value = (next(iter(axes.values())) if len(axes)>1 else
                 leaf.get("规格参数1-选择") if leaf.get("规格参数2-选择") else None)
        row = dict(sku)
        if value:
            first[sku["name"]] = str(value)
            if not row.get("_spec_path") and not row.get("spec_pic"):
                matches = [p for p in files if p.stem==str(value)]
                if len(matches)==1:
                    row["_spec_path"] = str(matches[0])
        prepared.append(row)
    return prepared, first


def _spec_binding_error(product: dict[str, Any], root: Path, *, browser=False) -> str:
    """有规格图时要求每个在售规格独立匹配，避免把「只」和「支」等差异猜成同一款。"""
    folder = root / (product.get("folders") or {}).get("spec", DEFAULT_FOLDERS["spec"])
    supported = list_images(folder)
    files = supported + list_unsupported_images(folder)
    direct = product.get("skus") or []
    if not files and not any(s.get("_spec_path") or s.get("spec_pic") for s in direct):
        return ""
    # 复用发布流程的同名和规范化匹配，跳过模板中不参与上架的规格。
    if browser:
        skus, first = _web_picture_rows(product, root)
    else:
        skus, first = direct or build_skus_from_product(product, folder), {}
    # 同名优先；规范化后若存在多张候选，不能默认采用目录中排在第一张的图。
    candidates: dict[str, list[Path]] = {}
    for file in supported:
        candidates.setdefault(normalize_asset_name(file.stem), []).append(file)
    used = {}
    missing = []
    for sku in skus:
        name = str(sku["name"])
        path = sku.get("_spec_path") or (folder / sku["spec_pic"] if sku.get("spec_pic") else None)
        if not path or not Path(path).is_file():
            missing.append(name)
            continue
        if not direct:
            matches = candidates.get(normalize_asset_name(name), [])
            exact = [file for file in matches if file.stem == name]
            choices = exact or matches
            if len(choices) > 1:
                return f"规格图匹配到多个文件：{name} → " + "、".join(file.name for file in choices)
            if choices and choices[0].resolve() != Path(path).resolve():
                return f"规格图匹配结果不一致：{name}，请核对图片文件名"
        image = Path(path).resolve()
        if image in used and not (name in first and first[name]==first.get(used[image]) and name!=used[image]):
            return f"规格图重复绑定：{used[image]}、{name} 同时匹配 {image.name}，请逐一核对"
        used[image] = name
    if missing:
        return ("规格图匹配失败，请将图片文件名改为对应规格名。未匹配规格："
                + "、".join(missing) + "；实际文件：" + ("、".join(p.name for p in files) or "无"))
    return ""


# 没有商品级覆盖时按两天发货。保留字符串，平台表单字段以文本传送。
DEFAULT_DELIVERY_DAYS = "2"


def _stock_delivery_days(product: dict[str, Any]) -> str:
    """抖店现货以天为单位，未指定时按业务要求承诺 48 小时内发货。"""
    for field in ("delivery_delay_day", "发货时效"):
        value = product.get(field)
        if value is not None and str(value).strip():
            return str(value).strip()
    return DEFAULT_DELIVERY_DAYS
