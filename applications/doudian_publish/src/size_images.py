"""选择商品本地或远程尺码图。已提供结构化尺码时不再触发额外识别。"""

from pathlib import Path  # 核对本地素材是否存在。
from typing import Any  # 飞书字段可能是文本或嵌套对象。

from domains.product.images import list_images

# 素材根下可能的尺码图目录名（按优先级）
SIZE_IMAGE_FOLDERS: tuple[str, ...] = (
    "尺码图",
    "尺码表",
    "size_chart",
    "size",
)

# 商品字典里可直接给的本地路径 / CDN
SIZE_IMAGE_PATH_KEYS: tuple[str, ...] = (
    "尺码图_路径",
    "尺码表_路径",
    "size_chart_path",
    "size_info_image_path",
)
SIZE_IMAGE_URL_KEYS: tuple[str, ...] = (
    "size_info_template_img",
    "尺码图_url",
    "尺码图URL",
    "size_chart_url",
)


def resolve_size_image_paths(
    product: dict[str, Any],
    asset_dir: str | Path | None = None,
) -> list[Path]:
    """收集本地尺码图：显式路径优先，否则扫素材根下约定目录。"""
    out: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        rp = p.resolve()
        if rp in seen or not p.is_file():
            return
        seen.add(rp)
        out.append(p)

    for key in SIZE_IMAGE_PATH_KEYS:
        raw = product.get(key)
        if raw:
            _add(Path(str(raw)))

    root = Path(str(asset_dir)) if asset_dir else None
    if root and root.is_dir():
        folders = dict(product.get("folders") or {})
        names = [folders["size"]] if folders.get("size") else list(SIZE_IMAGE_FOLDERS)
        for name in names:
            folder = root / str(name)
            for img in list_images(folder):
                _add(img)
                # AI 接口一次一张；先取目录里排序后的第一张即可
                if out:
                    return out[:1]
    return out[:1]


def resolve_size_image_url(product: dict[str, Any]) -> str | None:
    """若商品已带尺码图 CDN，直接返回（跳过再上传）。"""
    for key in SIZE_IMAGE_URL_KEYS:
        url = str(product.get(key) or "").strip()
        if url.startswith("http"):
            return url
    return None


def size_info_already_filled(product: dict[str, Any]) -> bool:
    """是否已有可用尺码模板 / 结构化尺码表（不必再走 AI）。"""
    tid = (
        product.get("size_info_template_id")
        or product.get("尺码模板ID")
        or product.get("尺码模版ID")
    )
    if tid not in (None, "", 0, "0"):
        return True
    si = product.get("size_info")
    if isinstance(si, dict):
        table = si.get("size_table") if isinstance(si.get("size_table"), dict) else si
        if isinstance(table, dict) and table.get("config_table"):
            return True
    return False


def needs_size_info_ai(
    product: dict[str, Any],
    *,
    size_image_url: str | None = None,
    size_image_paths: list[Path] | None = None,
) -> bool:
    """仅有尺码图、没有结构化尺码字段 → 需要调 AI 图析。"""
    if size_info_already_filled(product):
        return False
    if size_image_url or resolve_size_image_url(product):
        return True
    if size_image_paths:
        return True
    return False
