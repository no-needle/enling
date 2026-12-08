# -*- coding: utf-8 -*-
"""详情图预处理：给 ``gallery`` 里的 ``type=2`` 造合规横图。

为什么需要这个模块
------------------
拼多多对 ``goodsCommit/action/edit`` 里 ``gallery[]`` 的 ``type=2`` 元素有
**尺寸硬限制**（2026-12-07 审核驳回原文）::

    请重新上传第3张详情图，注意图片宽度应为480-1200px，高度应为1500px以内.

**注意高度上限是 1500，不是 500。** 早先看日志里的乱码（``高度应�?500px``）
误读成 500，把画布压到了 1200x500，图被缩得很小、两边大片白边。
以平台原文为准：**1500**。

详情页长图仍然普遍超限（素材包里多是 1200x2081、1200x1631、1200x2265），
所以还是要转。

同时把 ``type=2`` 整个去掉又不行——``submit`` 会报
``100143 商品详情图数量必须在1-100张之间``，因为它按 ``gallery`` 里
``type=2`` 的条数校验（这条 2026-12-07 也实测过）。

所以两个位置职责不同：

=================================  ==========================================
位置                                要什么
=================================  ==========================================
``gallery[] type=2``                **合规图**：宽 480-1200、高 ≤1500。
                                    这是「商品详情图」位，用于详情页导航/预览。
``decorationDetail`` / 楼层         **原图长图**：想多高都行。
                                    这是「商详装修」位，消费者真正滑动的详情页。
=================================  ==========================================

本模块负责把原图转成合规横图——**等比缩放后居中贴到白底画布上**，
不裁切、不变形，保证图片内容完整（裁切会切掉产品主体）。

知识点
------
- ``PIL.Image.thumbnail``：等比缩放到「不超过给定宽高」，会改原图；返回 None。
- ``Image.new`` + ``paste``：造白底画布再把缩图贴到正中。
- ``Image.LANCZOS``：高质量缩放下采样滤镜（缩小时比默认的 NEAREST 干净得多）。
- JPEG 存盘用 ``quality=90, optimize=True``：平台侧还会再压一次
  （``pic_operations`` 里 quality/80），所以本地别再压低。
"""

from __future__ import annotations

# pathlib：路径处理，比 os.path 的字符串拼接清楚。
from pathlib import Path

# typing：类型标注。
from typing import Any

from common.runlog import get_logger

logger = get_logger("pdd.image_prep")

__all__ = [
    "DETAIL_MIN_WIDTH",
    "DETAIL_MAX_WIDTH",
    "DETAIL_MAX_HEIGHT",
    "detail_thumb_size_ok",
    "make_detail_thumb",
]

# 平台限制（驳回文案原文）。
#
# **高度上限 1500，不是 500**。2026-12-07 第一次改的时候把日志里那段乱码
# （``高度应�?500px``）读成了 500，画布压到 1200x500，图被缩得很小、
# 两边一大片白边。以平台原文为准：宽度 480-1200、高度 1500 以内。
DETAIL_MIN_WIDTH = 480
DETAIL_MAX_WIDTH = 1200
DETAIL_MAX_HEIGHT = 1500

# 画布用纯白：拼多多详情图位背景是白的，贴白底看不出边界。
_BACKDROP = (255, 255, 255)


def detail_thumb_size_ok(width: int, height: int) -> bool:
    """判断一组宽高是否符合 ``gallery type=2`` 的限制。"""
    return (
        DETAIL_MIN_WIDTH <= int(width) <= DETAIL_MAX_WIDTH
        and 0 < int(height) <= DETAIL_MAX_HEIGHT
    )


def make_detail_thumb(
    source: str | Path,
    target: str | Path,
    *,
    max_width: int = DETAIL_MAX_WIDTH,
    max_height: int = DETAIL_MAX_HEIGHT,
) -> dict[str, Any]:
    """把一张原图转成 ``gallery type=2`` 能用的合规横图。

    做法：造一张 ``max_width x max_height`` 的白底画布，把原图**等比缩到
    不超出画布**，然后居中贴上。这样：

    - 原图比画布矮（比如 1200x300 的横幅）→ 居中贴，左右留白；
    - 原图比画布高（详情页长图）→ 缩到高度恰好 ``max_height``，两边留白；
    - **永远不会裁掉内容，也不会拉伸变形**。

    :param source: 原图路径
    :param target: 输出路径（JPEG）
    :param max_width: 画布宽，默认 1200（平台上限，取上限让图更清楚）
    :param max_height: 画布高，默认 1500（平台上限）

    :return: ``{"path": str, "width": int, "height": int, "source_size": [w, h]}``
    """
    # PIL 只在真正要处理图片时才导入：这个包不是所有 pdd 流程都要，
    # 顶部无脑 import 会让没装 Pillow 的环境连模块都加载不了。
    from PIL import Image

    src = Path(source)
    dst = Path(target)
    if not src.is_file():
        raise FileNotFoundError("原图不存在: %s" % src)

    with Image.open(src) as img:
        # 统一成 RGB：PNG 带 alpha 直接贴到白底会变黑边，先铺白再转 RGB。
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            base = Image.new("RGB", rgba.size, _BACKDROP)
            base.paste(rgba, mask=rgba.split()[-1])
            work = base
        else:
            work = img.convert("RGB")
        src_w, src_h = work.size

        # thumbnail 原地等比缩放，取「不超过画布」的最大尺寸
        thumb = work.copy()
        thumb.thumbnail((max_width, max_height), Image.LANCZOS)

        canvas = Image.new("RGB", (max_width, max_height), _BACKDROP)
        offset = (
            (max_width - thumb.width) // 2,
            (max_height - thumb.height) // 2,
        )
        canvas.paste(thumb, offset)

        dst.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(dst, format="JPEG", quality=90, optimize=True)

    result = {
        "path": str(dst),
        "width": max_width,
        "height": max_height,
        "source_size": [src_w, src_h],
    }
    logger.info(
        "步骤:详情图缩略图已生成 %s %dx%d -> %dx%d",
        src.name,
        src_w,
        src_h,
        max_width,
        max_height,
    )
    return result
