# -*- coding: utf-8 -*-
"""素材包解压目录 → 上架用的四类图位（主图 / 详情 / 规格 / 白底）。

为什么要按目录分
----------------
飞书的素材包（``素材附件`` / ``其他图片`` 那两个 zip）解压后，运营已经按用途
分好子目录了，直接读目录名就能拿到图位归属，比按文件名猜、按宽高比猜都稳：

.. code-block:: text

    <zip 名>/
      电脑端主图-其他素材/     主图轮播（拼多多 gallery type=1）
      详情页切片-其他素材/     详情长图（gallery type=2 + decorationDetail 楼层）
      规格图/                 每个 SKU 一张（skus[].thumb_url）
      白底图/                 白底图（prefillWhitePic）
      手机端主图-其他素材/     只给抖店用，拼多多不收
      透明图/                 PNG 透明图，拼多多不收

2026-12-05 用真实素材包（``产妇护垫.zip``）实测确认过这个结构。

排序规则
--------
目录内按**文件名里的数字**升序（``01.jpg`` → 1、``02.jpg`` → 2、
``00_详情首图.jpg`` → 0），和运营命名习惯一致：数字最小的就是首图。
没数字的文件排在同目录末尾，保持字典序。

依赖
----
- ``pathlib``：路径与目录遍历。
- ``re``：从文件名里抽排序数字。
- ``dataclasses``：图位集合。
"""

from __future__ import annotations

# dataclass：把四类图位打包成一个对象，避免调用方传一堆 list。
from dataclasses import dataclass, field

# logging：记录分流结果，素材包不规范时好排查。
import logging

# pathlib：目录遍历与后缀判断。
from pathlib import Path

# re：文件名的数字排序。
import re

__all__ = [
    "ImageSet",
    "AssetImageError",
    "split_asset_images",
]

logger = logging.getLogger(__name__)

# 认作图片的后缀（素材包里主要是 jpg，白底/透明图偶尔是 png）。
IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})

# 目录名 → 用途。按「命中即停」的顺序匹配，长的关键词放前面，
# 避免「手机端主图」被「主图」先吃掉。
_DIR_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("mobile_main", ("手机端主图", "手机主图", "手机端主图轮播", "手机主图轮播")),
    ("detail", ("详情页切片", "详情切片", "详情页", "详情图")),
    ("spec", ("规格图", "规格图片", "sku图", "SKU图")),
    ("white", ("白底图", "白底")),
    ("transparent", ("透明图",)),
    ("main", ("电脑端主图", "电脑主图", "主图轮播", "主图")),
)


class AssetImageError(Exception):
    """素材目录结构不符合约定（找不到任何可用图位）。"""


@dataclass
class ImageSet:
    """一个素材包分流后的四类图片（都是本地绝对/相对路径，按展示顺序排好）。"""

    # 主图轮播：gallery 里 type=1
    mains: list[Path] = field(default_factory=list)
    # 详情长图：gallery 里 type=2，并且逐层写 decorationDetail
    details: list[Path] = field(default_factory=list)
    # 规格图：按 SKU 顺序一一对应，写进 skus[].thumb_url
    specs: list[Path] = field(default_factory=list)
    # 白底图：prefillWhitePic，可缺
    white: Path | None = None
    # 素材根目录（上传图床后用来拼相对路径）
    root: Path | None = None
    # 被跳过的目录 → 文件数（手机端主图、透明图等）
    ignored: dict[str, int] = field(default_factory=dict)

    def all_images(self) -> list[Path]:
        """四类图位的合集，用于一次性上传图床。"""
        out = list(self.mains) + list(self.details) + list(self.specs)
        if self.white is not None:
            out.append(self.white)
        return out

    def summary(self) -> dict[str, object]:
        """给日志/报告用的摘要。"""
        return {
            "mains": len(self.mains),
            "details": len(self.details),
            "specs": len(self.specs),
            "white": self.white.name if self.white else None,
            "ignored": dict(self.ignored),
            "root": str(self.root) if self.root else None,
        }


def _natural_key(path: Path) -> tuple:
    """按文件名里的第一个数字排序，没有数字的排后面。

    ``01.jpg`` → (0, 1, '01.jpg')；``00_详情首图.jpg`` → (0, 0, ...)；
    ``封面.jpg`` → (1, 0, '封面.jpg')，排在所有带数字的后面。
    """
    match = re.search(r"(\d+)", path.stem)
    if match:
        return (0, int(match.group(1)), path.name)
    return (1, 0, path.name)


def _dir_kind(name: str) -> str | None:
    """目录名 → 用途键；认不出返回 None。"""
    text = name.replace(" ", "")
    for kind, keywords in _DIR_RULES:
        if any(word in text for word in keywords):
            return kind
    return None


def _images_of(folder: Path) -> list[Path]:
    """一个目录下的图片文件，按数字排序。"""
    files = [
        p
        for p in folder.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES
    ]
    return sorted(files, key=_natural_key)


def split_asset_images(
    root: str | Path,
    *,
    include_detail_first: bool = True,
) -> ImageSet:
    """把素材包解压目录分流成四类图位。

    支持两种层级：直接给「含子目录的那一层」，或给它的上一级（会自动往下找）。

    :param include_detail_first: 详情目录里的 ``00_详情首图.jpg`` 是否算进详情图。
        实测素材包里它和主图 ``01.jpg`` **不是同一张**（aHash 距离 26），
        所以默认算进去；想对齐「18 层」的抓包就传 False。

    :raises AssetImageError: 一个可用图位都没找到（目录传错或包是空的）。
    """
    base = Path(root)
    if not base.is_dir():
        raise AssetImageError(f"素材目录不存在: {base}")

    # 往下找一层：zip 解压通常多套一个「包名/」目录。
    # 判断依据是「这一层自己有没有图片」——有就说明已经到底了。
    candidates = [base] + [p for p in base.iterdir() if p.is_dir()]
    if any(_images_of(p) for p in [base]):
        candidates = [base]
    elif not any(
        _dir_kind(p.name) for p in base.iterdir() if p.is_dir()
    ):
        # 当前层没有按用途命名的目录，往下探一层
        deeper = [
            child
            for p in base.iterdir()
            if p.is_dir()
            for child in ([p] if any(_dir_kind(q.name) for q in p.iterdir() if q.is_dir()) else [])
        ]
        if deeper:
            candidates = deeper

    result = ImageSet()
    seen_kinds: dict[str, list[Path]] = {}
    for folder in candidates:
        if not folder.is_dir():
            continue
        for child in sorted(folder.iterdir()):
            if not child.is_dir():
                continue
            kind = _dir_kind(child.name)
            files = _images_of(child)
            if kind is None:
                if files:
                    result.ignored[child.name] = len(files)
                continue
            if kind in ("mobile_main", "transparent"):
                result.ignored[child.name] = len(files)
                continue
            seen_kinds.setdefault(kind, []).extend(files)
            result.root = folder

    result.mains = seen_kinds.get("main", [])
    result.details = seen_kinds.get("detail", [])
    result.specs = seen_kinds.get("spec", [])
    whites = seen_kinds.get("white", [])
    result.white = whites[0] if whites else None
    if whites[1:]:
        result.ignored.setdefault("白底图(多余)", len(whites) - 1)

    if not include_detail_first and result.details:
        # 首图文件名形如 00_详情首图.jpg（数字最小那张）
        head = result.details[0]
        if "详情首图" in head.name or head.stem.startswith("00"):
            result.details = result.details[1:]

    if not result.all_images():
        raise AssetImageError(
            f"素材目录里没有认出任何图位（主图/详情/规格/白底）: {base}"
        )

    logger.info("步骤:素材分流 %s", result.summary())
    return result
