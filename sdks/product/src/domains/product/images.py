"""统一素材目录、图片筛选与自然排序，让各渠道对同一压缩包得到相同顺序。"""

import re  # 拆出文件名里的数字，统一规格名称的空白。
from pathlib import Path  # 枚举素材文件并按真实路径去重。
from typing import Any  # 排序键包含数字和文字两类值。

DEFAULT_FOLDERS: dict[str, str] = {
    "pc": "电脑端主图-其他素材",
    "phone": "手机端主图-其他素材",
    "white": "白底图",
    "detail": "详情页切片-其他素材",
    "spec": "规格图",
    # 仅有尺码图、无结构化尺码表时：上传后调 size_info AI 图析
    "size": "尺码图",
}


def natural_sort_key(path: Path | str) -> tuple[Any, ...]:
    """素材排序键：**数字感知**，``2.jpg`` 排在 ``10.jpg`` 前面。

    为什么不能直接 ``sorted(name)``
    ------------------------------
    纯字符串排序下 ``1.jpg, 10.jpg, 2.jpg, 3.jpg``——素材包若不是补零命名
    （``01.jpg``/``02.jpg``），轮播图第 2 张就会跳到 ``10.jpg``，详情切片也会错序。
    运营给的不同产品包命名习惯并不统一，所以统一走数字感知排序。

    实现要点：``re.split`` 带捕获组会把字符串切成 [文本, 数字, 文本, ...]；
    每段再用 ``(0, 文本)`` / ``(1, 整数)`` 打标签，避免 str 与 int 直接比较
    抛 ``TypeError``（两个文件名段结构不同时会遇到）。

    入参兼容 ``Path`` 与 ``str``（调用方有时只有文件名）。
    """
    name = path.name if isinstance(path, Path) else str(path)
    parts = re.split(r"(\d+)", name.casefold())
    key = tuple(
        (1, int(piece)) if piece.isdigit() else (0, piece) for piece in parts
    )
    return (*key, name)


# 抖店 `batchupload` 可直传的后缀（主图/详情统一）。
IMAGE_SUFFIXES: tuple[str, ...] = (".jpg", ".jpeg", ".png")

# 已知是图片、但抖店不接受直传的后缀：不静默丢，改为在报告里 warn。
UNSUPPORTED_IMAGE_SUFFIXES: tuple[str, ...] = (
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".avif",
)


def list_images(folder: Path) -> list[Path]:
    """列出目录下 jpg/jpeg/png，按**数字感知**文件名排序。"""
    if not folder.is_dir():
        return []
    files: list[Path] = []
    for ext in IMAGE_SUFFIXES:
        files.extend(folder.glob(f"*{ext}"))
        files.extend(folder.glob(f"*{ext.upper()}"))
    uniq = {p.resolve(): p for p in files}
    return sorted(uniq.values(), key=natural_sort_key)


def list_unsupported_images(folder: Path) -> list[Path]:
    """列出「是图片但抖店不吃」的文件（webp/gif/…），供上架报告提示。

    为什么不直接报错：一张 webp 白底图不该阻断整单；但静默忽略会让
    提交包少图、审核更严，所以要能在报告里看到到底丢了哪几个文件。
    """
    if not folder.is_dir():
        return []
    found = [
        p
        for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in UNSUPPORTED_IMAGE_SUFFIXES
    ]
    return sorted(found, key=natural_sort_key)


def normalize_asset_name(name: str) -> str:
    """素材文件名/规格名的规范化形式，用于「容错匹配」。

    不同素材包对同一规格的写法会差在这些地方：
    全角括号 ``【2斤】`` vs 半角 ``[2斤]``、``（`` vs ``(``、顿号/逗号、
    中间夹空格、英文大小写。规范化后比对，避免「规格名和图片名看着一样，
    代码却绑不上图」这种静默失败。
    """
    table = str.maketrans(
        {
            "（": "(",
            "）": ")",
            "【": "[",
            "】": "]",
            "〔": "[",
            "〕": "]",
            "，": ",",
            "、": ",",
            "：": ":",
            "；": ";",
            "－": "-",
            "—": "-",
            "　": " ",
        }
    )
    text = str(name or "").translate(table).casefold().strip()
    return re.sub(r"\s+", "", text)
