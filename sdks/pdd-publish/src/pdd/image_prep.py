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

本模块负责把原图转成合规图——**等比缩小，不裁切、不补白边**（2026-12-14 起
不再套 1200x1500 白底画布）；原图本来就在限制内的保持原尺寸，不放大、不变形。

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

from taskhub_core.runlog import get_logger

logger = get_logger("pdd.image_prep")


def image_size_header(path: str | Path) -> tuple[int, int]:
    """**不依赖任何图像库**地读图片宽高，只解析文件头。

    为什么需要
    ----------
    ``decorationDetail`` 的每个楼层都要带 ``width`` / ``height``（前端拿它算
    占位高度）。早先只有 PIL → cv2 两条路，测试机两个库都没装，于是 15 张
    详情图全部报「量不出图片宽高」被跳过，装修楼层一张都没提交 ——
    而 ``gallery`` 里的原图又因为超高会被审核驳回，等于两头落空。

    文件头里本来就有宽高：JPEG 在 SOF 段、PNG 在 IHDR 段，读几十字节就够，
    比把整张图解码进内存快得多，也不占内存。

    支持的格式：JPEG / PNG（素材包只会是这两种）。

    :raises ValueError: 不是 JPEG/PNG，或文件被截断读不到 SOF/IHDR。
    """
    data = Path(path).read_bytes()

    # ── PNG：8 字节签名 + IHDR（宽高是大端 uint32，紧跟在 8 字节长度/类型之后）
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise ValueError("PNG 缺少 IHDR 段")
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        return width, height

    # ── JPEG：逐段扫描，找到 SOFn（0xC0-0xCF，排除 C4/C8/CC 三个非 SOF 段）
    if data[:2] != b"\xff\xd8":
        raise ValueError("不是 JPEG/PNG（文件头 %r）" % data[:4])

    pos = 2
    total = len(data)
    while pos + 4 <= total:
        if data[pos] != 0xFF:
            pos += 1  # 段间可能有填充字节，向前挪一格继续找
            continue
        marker = data[pos + 1]
        # 填充/无长度的标记：跳过
        if marker in (0xFF, 0x01) or 0xD0 <= marker <= 0xD9:
            pos += 2
            continue
        seg_len = int.from_bytes(data[pos + 2:pos + 4], "big")
        if seg_len < 2:
            raise ValueError("JPEG 段长度非法")
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            # SOFn 结构: FF Cn | len(2) | precision(1) | height(2) | width(2)
            if pos + 9 > total:
                raise ValueError("JPEG SOF 段被截断")
            height = int.from_bytes(data[pos + 5:pos + 7], "big")
            width = int.from_bytes(data[pos + 7:pos + 9], "big")
            return width, height
        pos += 2 + seg_len

    raise ValueError("JPEG 里找不到 SOF 段（文件可能被截断）")

__all__ = [
    "image_size_header",
    "DETAIL_MIN_WIDTH",
    "DETAIL_MAX_WIDTH",
    "DETAIL_MAX_HEIGHT",
    "detail_thumb_size_ok",
    "make_detail_thumb",
    "MAIN_MIN_SIDE",
    "main_size_ok",
    "main_target_size",
    "make_main_image",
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

# 轮播图（主图，``gallery type=1``）的限制。2026-12-14 审核驳回原文：
#
#     请重新上传第1张轮播图，注意图片应满足以下要求：
#     1. 宽高比例为1：1或3:4； 2. 宽高须超过480px
#
# 与详情图是**两套规则**，早先只校验了详情图，主图原样直传，比例/尺寸不合规
# 就会被驳回——而且驳回说的是「第 1 张轮播图」，运营得自己去后台猜是哪张。
MAIN_MIN_SIDE = 480          # 宽和高都必须严格超过它
MAIN_RATIO_SQUARE = (1, 1)   # 允许比例之一
MAIN_RATIO_PORTRAIT = (3, 4) # 允许比例之二（宽:高）
# 比例容差：像素取整 + 素材轻微偏差，2% 以内视为该比例。
_MAIN_RATIO_TOLERANCE = 0.02
# 判定「接近 3:4」的区间：3/4=0.75。落在 0.70–0.80 就当竖版，否则按方图处理。
_MAIN_PORTRAIT_LOW = 0.70
_MAIN_PORTRAIT_HIGH = 0.80
# 输出尺寸：都远超 480 的下限，同时不至于太大拖慢上传。
MAIN_SQUARE_SIDE = 800       # 1:1 → 800x800
MAIN_PORTRAIT_SIZE = (900, 1200)  # 3:4 → 900x1200


def main_size_ok(width: int, height: int) -> bool:
    """判断一组宽高是否符合轮播图（``gallery type=1``）的限制。

    两个条件同时成立才算合规：

    1. 宽高比是 **1:1 或 3:4**（容差 2%，吸收像素取整误差）；
    2. **宽和高都严格超过 480px** —— 平台原文是「宽高须超过480px」，
       480 本身不算过。
    """
    if not width or not height:
        return False
    if width <= MAIN_MIN_SIDE or height <= MAIN_MIN_SIDE:
        return False
    ratio = width / height
    square = MAIN_RATIO_SQUARE[0] / MAIN_RATIO_SQUARE[1]   # 1.0
    portrait = MAIN_RATIO_PORTRAIT[0] / MAIN_RATIO_PORTRAIT[1]  # 0.75
    return (
        abs(ratio - square) <= _MAIN_RATIO_TOLERANCE
        or abs(ratio - portrait) <= _MAIN_RATIO_TOLERANCE
    )


def main_target_size(width: int, height: int) -> tuple[int, int, int, int]:
    """按原图比例挑一种合规画布，返回 ``(画布宽, 画布高, 比例分子, 比例分母)``。

    竖图（比例落在 0.70–0.80）走 **3:4**，其余一律走 **1:1**。

    为什么竖图不强行做成 1:1：3:4 的图塞进方画布后左右会留大片白边，
    商品被压得很小；反过来方图塞进 3:4 也会上下留白。按原图意图选比例，
    视觉最接近运营自己裁的效果。
    """
    ratio = (width / height) if height else 1.0
    if _MAIN_PORTRAIT_LOW <= ratio <= _MAIN_PORTRAIT_HIGH:
        w, h = MAIN_PORTRAIT_SIZE
        return w, h, MAIN_RATIO_PORTRAIT[0], MAIN_RATIO_PORTRAIT[1]
    return MAIN_SQUARE_SIDE, MAIN_SQUARE_SIDE, MAIN_RATIO_SQUARE[0], MAIN_RATIO_SQUARE[1]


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
    """把一张原图转成 ``gallery type=2`` 能用的合规缩略图。

    做法：只做**等比缩小**，不裁切、不套白底画布、不放大小图：

    - 原图宽高都在 ``max_width x max_height`` 内 → 保持原尺寸；
    - 详情页长图（如 1200x2081）→ 缩到高度 1500，宽度按比例得到约 865；
    - 方图 1200x1200 仍是 1200x1200，不会被强行改成 1200x1500；
    - 输出尺寸以实际缩放结果为准，日志和返回值都记录实际宽高。

    :param source: 原图路径
    :param target: 输出路径（JPEG）
    :param max_width: 最大宽度，默认 1200（平台上限）
    :param max_height: 最大高度，默认 1500（平台上限）

    :return: ``{"path": str, "width": int, "height": int, "source_size": [w, h]}``
    """
    # 图像库是**延迟导入**的：不是所有 pdd 流程都要处理图片，顶部无脑 import
    # 会让没装 Pillow 的环境连模块都加载不了。
    #
    # **兜底顺序 PIL → cv2**（2026-12-09 加）：``requirements.txt`` 里一直有
    # ``opencv-python-headless``，但 Pillow 早先漏登记，测试机因此直接报
    # ``No module named 'PIL'``，15 张详情图全部转码失败、只能拿原图上架。
    # 两条都没有才真的抛错——此时错误信息要指名该装什么，而不是一句 ModuleNotFound。
    src = Path(source)
    dst = Path(target)
    if not src.is_file():
        raise FileNotFoundError("原图不存在: %s" % src)

    try:
        from PIL import Image
    except ModuleNotFoundError:
        Image = None  # type: ignore[assignment]

    if Image is not None:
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

            # thumbnail 原地等比缩放：只缩，不裁，不套画布
            thumb = work.copy()
            thumb.thumbnail((max_width, max_height), Image.LANCZOS)
            new_w, new_h = thumb.width, thumb.height

            dst.parent.mkdir(parents=True, exist_ok=True)
            # **直接存缩放后的图，不再贴 1200x1500 白底画布**（2026-12-14 杰哥要求）。
            #
            # 早先的做法是「缩到不超过画布 → 居中贴到固定尺寸白底 → 存画布」，
            # 1200x2000 的长图会被压成 900x1500 贴在 1200x1500 上，左右各留
            # 150px 白边。视觉上像图被裁小了，运营看到会以为做了裁切。
            #
            # 现在只做等比缩放，产物尺寸就是缩放后的真实尺寸（900x1500），
            # 既满足「宽度 480-1200、高度 1500 以内」，又保持原图比例和内容完整，
            # 没有任何人为留白。quality 提到 92：少了白边填充，同样体积下细节更多。
            thumb.save(dst, format="JPEG", quality=92, optimize=True)
    else:
        # ── cv2 兜底 ──────────────────────────────────────────────
        # cv2 的 resize 用 INTER_AREA（缩小时最平滑），语义和 PIL 的 LANCZOS 接近。
        # 与 PIL 分支保持一致：**只等比缩放，不套画布、不留白边**。
        try:
            import cv2  # type: ignore[import-not-found]
            import numpy as np  # type: ignore[import-not-found]
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "详情图转码需要图像库，但 Pillow 和 OpenCV 都没装。"
                "请执行：pip install Pillow  （或 pip install -r requirements.txt）"
                f"  原始错误：{exc}"
            ) from exc

        raw = cv2.imread(str(src), cv2.IMREAD_UNCHANGED)
        if raw is None:
            raise ValueError(f"cv2 读不出图片: {src}")
        # 带 alpha 的先铺白底，避免转 RGB 后出现黑边
        if raw.ndim == 3 and raw.shape[2] == 4:
            alpha = raw[:, :, 3:4].astype(np.float32) / 255.0
            rgb = raw[:, :, :3].astype(np.float32)
            backdrop = np.array(_BACKDROP, dtype=np.float32).reshape(1, 1, 3)
            raw = (rgb * alpha + backdrop * (1.0 - alpha)).astype(np.uint8)
        src_h, src_w = raw.shape[:2]

        # 只缩不放：scale 上限 1.0，原图本来就合规时保持原尺寸
        scale = min(1.0, max_width / src_w, max_height / src_h)
        new_w = max(1, int(round(src_w * scale)))
        new_h = max(1, int(round(src_h * scale)))
        if (new_w, new_h) != (src_w, src_h):
            resized = cv2.resize(raw, (new_w, new_h), interpolation=cv2.INTER_AREA)
        else:
            resized = raw

        dst.parent.mkdir(parents=True, exist_ok=True)
        # 直接写缩放结果，不再合成白底画布
        if not cv2.imwrite(str(dst), resized, [int(cv2.IMWRITE_JPEG_QUALITY), 92]):
            raise ValueError(f"cv2 写不出图片: {dst}")

    result = {
        "path": str(dst),
        "width": new_w,
        "height": new_h,
        "source_size": [src_w, src_h],
    }
    logger.info(
        "步骤:详情图缩略图已生成 %s %dx%d -> %dx%d",
        src.name,
        src_w,
        src_h,
        new_w,
        new_h,
    )
    return result


def make_main_image(
    source: str | Path,
    target: str | Path,
) -> dict[str, Any]:
    """把一张原图转成合规**轮播图**（``gallery type=1``）。

    与 :func:`make_detail_thumb` 是同一套画布算法（等比缩放 + 白底居中，
    不裁切不变形），差别只在**画布尺寸由原图比例决定**：

    - 竖图（比例 0.70–0.80）→ 900x1200（3:4）
    - 其余              → 800x800 （1:1）

    两个尺寸都远高于平台 480px 下限，比例也正好是平台允许的两种之一。

    为什么主图要单独处理
    --------------------
    轮播图与详情图是**两套完全不同的规则**（2026-12-14 审核驳回原文）::

        请重新上传第1张轮播图，注意图片应满足以下要求：
        1. 宽高比例为1：1或3:4； 2. 宽高须超过480px

    早先代码只校验详详情图，主图原样直传，比例或尺寸不合规就被驳回；
    而驳回文案只说「第 1 张轮播图」，运营得回后台自己找是哪张。

    :return: ``{"path", "width", "height", "ratio", "source_size"}``
    """
    src = Path(source)
    dst = Path(target)
    # 先量原图，再按它的意图挑画布——量不出来就不猜，直接抛。
    src_w, src_h = image_size_header(src)
    canvas_w, canvas_h, ratio_num, ratio_den = main_target_size(src_w, src_h)

    # **主图必须自己套画布，不能复用 make_detail_thumb**（2026-12-14 拆开）。
    #
    # 详情图现在改成「只等比缩放、不套画布」，产物尺寸随原图比例走
    # （比如 900x1500）。而轮播图的要求是**比例必须是 1:1 或 3:4**，
    # 差一点就被驳回——所以必须缩放到画布内再贴到固定比例的白底上，
    # 让产物严格等于 800x800 或 900x1200。
    #
    # 两者需求相反：
    #   详情图：保原比例、不许有白边（杰哥要求「不能裁剪」的观感）
    #   主图  ：保固定比例、允许白边（否则比例不合规）
    try:
        from PIL import Image

        with Image.open(src) as img:
            if img.mode in ("RGBA", "LA", "P"):
                rgba = img.convert("RGBA")
                base = Image.new("RGB", rgba.size, _BACKDROP)
                base.paste(rgba, mask=rgba.split()[-1])
                work = base
            else:
                work = img.convert("RGB")
            thumb = work.copy()
            thumb.thumbnail((canvas_w, canvas_h), Image.LANCZOS)
            canvas = Image.new("RGB", (canvas_w, canvas_h), _BACKDROP)
            canvas.paste(
                thumb,
                ((canvas_w - thumb.width) // 2, (canvas_h - thumb.height) // 2),
            )
            dst.parent.mkdir(parents=True, exist_ok=True)
            canvas.save(dst, format="JPEG", quality=92, optimize=True)
    except ModuleNotFoundError:
        # 没有 Pillow 时用 cv2 做同一件事
        try:
            import cv2  # type: ignore[import-not-found]
            import numpy as np  # type: ignore[import-not-found]
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "轮播图规范化需要图像库，但 Pillow 和 OpenCV 都没装。"
                "请执行：pip install Pillow"
            ) from exc
        raw = cv2.imread(str(src), cv2.IMREAD_UNCHANGED)
        if raw is None:
            raise ValueError(f"cv2 读不出图片: {src}")
        if raw.ndim == 3 and raw.shape[2] == 4:
            alpha = raw[:, :, 3:4].astype(np.float32) / 255.0
            rgb = raw[:, :, :3].astype(np.float32)
            backdrop = np.array(_BACKDROP, dtype=np.float32).reshape(1, 1, 3)
            raw = (rgb * alpha + backdrop * (1.0 - alpha)).astype(np.uint8)
        h0, w0 = raw.shape[:2]
        scale = min(canvas_w / w0, canvas_h / h0)
        nw, nh = max(1, int(round(w0 * scale))), max(1, int(round(h0 * scale)))
        resized = cv2.resize(raw, (nw, nh), interpolation=cv2.INTER_AREA)
        canvas = np.full((canvas_h, canvas_w, 3), _BACKDROP[0], dtype=np.uint8)
        canvas[:, :] = np.array(_BACKDROP[::-1], dtype=np.uint8)
        top, left = (canvas_h - nh) // 2, (canvas_w - nw) // 2
        canvas[top:top + nh, left:left + nw] = resized
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not cv2.imwrite(str(dst), canvas, [int(cv2.IMWRITE_JPEG_QUALITY), 92]):
            raise ValueError(f"cv2 写不出图片: {dst}")

    result = {
        "path": str(dst),
        "width": canvas_w,
        "height": canvas_h,
        "ratio": "%d:%d" % (ratio_num, ratio_den),
        "source_size": [src_w, src_h],
    }
    logger.info(
        "步骤:轮播图已规范化 %s %dx%d -> %dx%d (%d:%d)",
        src.name,
        src_w,
        src_h,
        canvas_w,
        canvas_h,
        ratio_num,
        ratio_den,
    )
    return result
