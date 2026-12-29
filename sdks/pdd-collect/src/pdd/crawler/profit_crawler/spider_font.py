"""拼多多商品报表的动态字体数字解码。

为什么需要本模块：商品总成交接口为防抓取，会把金额、访客数、转化率等数字
替换为私用区字符（U+E000-U+F8FF），并在每次页面刷新时下发一份新的 TTF，
同时随机改变「字形 → 私用区码点」的映射。仅按上次捕获的码表硬编码会读错。

本模块不修改公共 ``PddClient``，只做离线、可解释的字体匹配：
1. 用 Pillow 的 FreeType 绑定加载响应字节，遍历私用区找到有轮廓的 10 个字形；
2. 用与生成静态模板完全相同的裁剪/缩放/模糊步骤归一化每个字形；
3. 与内嵌的 Arial 0-9 模板计算像素均方误差（MSE），取距离最小且明显优于
   第二候选的数字；
4. 必须恰好得到 0-9 十个互不重复的映射，否则显式报错，绝不静默写错财务数字。

日志与异常只包含错误类别/数量，不包含 Cookie、anti-content 或原始 PUA 文本。
"""

# io：把接口返回的字体字节包装成文件对象，供 Pillow 读取而不写磁盘。
import io
# typing：类型标注。
from typing import Dict, Optional

# numpy：高效计算归一化字形的均方误差距离。
import numpy as np
# Pillow：加载 TTF；其中 FreeTypeFont 负责取字形，Image/ImageDraw/ImageFilter
# 负责把字形渲染并归一化为固定尺寸灰度图。
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# 内嵌的 0-9 参考模板，避免依赖部署机的 Arial 版本。
from .spider_font_template import load_digit_templates

# 模板归一化参数必须与生成脚本一致，否则同一字形的距离会无意义地变大。
_CANVAS_WIDTH = 32
_CANVAS_HEIGHT = 40
_FONT_SIZE = 160
_MAX_FONT_BYTES = 2 * 1024 * 1024
_PUA_START = 0xE000
_PUA_END = 0xF8FF
# 实测 5 份动态字体 50 个字形的最佳 MSE 约为 0.0014-0.0274，次佳约 0.05-0.175；
# 阈值留出一定字体抗锯齿差异余量，同时要求最佳明显优于次佳以拒绝模糊字形。
_MAX_BEST_MSE = 0.08
_MAX_SECOND_RATIO = 0.80


class SpiderFontError(ValueError):
    """动态字体无效、字形不可识别或响应含未解码私用区字符。"""


def _normalize_image(image: Image.Image) -> np.ndarray:
    """裁剪非零区域、等比例缩放到 28x36、居中贴到 32x40 并高斯模糊。"""

    bbox = image.getbbox()
    if bbox is None:
        return np.zeros((_CANVAS_HEIGHT, _CANVAS_WIDTH), dtype=np.float32)
    crop = image.crop(bbox).resize(
        (_CANVAS_WIDTH - 4, _CANVAS_HEIGHT - 4), Image.Resampling.LANCZOS
    )
    canvas = Image.new("L", (_CANVAS_WIDTH, _CANVAS_HEIGHT), 0)
    canvas.paste(
        crop,
        ((_CANVAS_WIDTH - crop.width) // 2, (_CANVAS_HEIGHT - crop.height) // 2),
    )
    canvas = canvas.filter(ImageFilter.GaussianBlur(0.7))
    return np.asarray(canvas, dtype=np.float32) / 255.0


def _normalize_glyph(font: ImageFont.FreeTypeFont, char: str) -> np.ndarray:
    """用 FreeType 渲染单个字符并按模板规则归一化。"""

    bbox = font.getbbox(char)
    if bbox is None:
        raise SpiderFontError("动态字体字形缺少边界框")
    x0, y0, x1, y1 = bbox
    width, height = x1 - x0, y1 - y0
    if width <= 0 or height <= 0:
        raise SpiderFontError("动态字体字形尺寸无效")
    image = Image.new("L", (width + 8, height + 8), 0)
    ImageDraw.Draw(image).text((4 - x0, 4 - y0), char, font=font, fill=255)
    return _normalize_image(image)


class SpiderFontDecoder:
    """一份动态字体响应对应的私用区 → 数字映射。

    构造时一次性完成字形识别，后续每个字段只做 O(字符串长度) 替换；同一份
    字体可以解码该次商品响应里的全部字符串。未知 PUA 字符在非严格模式原样
    保留，核心必填指标则使用严格模式，避免把伪装字符误当真实数值入库。
    """

    def __init__(self, ttf_bytes: bytes) -> None:
        if not isinstance(ttf_bytes, (bytes, bytearray)) or not ttf_bytes:
            raise SpiderFontError("动态字体响应为空")
        if len(ttf_bytes) > _MAX_FONT_BYTES:
            raise SpiderFontError("动态字体响应超过安全大小上限")
        raw = bytes(ttf_bytes)
        if raw[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
            raise SpiderFontError("动态字体响应不是受支持的 TTF/OpenType 格式")
        # 参考模板是模块级静态常量，只读使用，不修改共享数组。
        self._reference = load_digit_templates().reshape(10, -1).astype(np.float32) / 255.0
        self._mapping: Dict[str, str] = {}
        try:
            # BytesIO 让 Pillow 直接从内存加载，避免把可疑响应写入临时文件。
            font = ImageFont.truetype(io.BytesIO(raw), _FONT_SIZE)
        except Exception as exc:  # noqa: BLE001 - 底层异常文本可能含不必要细节
            raise SpiderFontError("动态字体加载失败") from exc
        recognised: Dict[str, str] = {}
        for codepoint in range(_PUA_START, _PUA_END + 1):
            char = chr(codepoint)
            try:
                # 先检查是否有轮廓，过滤 .notdef 空字形和未映射码点。
                mask = font.getmask(char)
                if mask.getbbox() is None:
                    continue
                glyph = _normalize_glyph(font, char)
            except SpiderFontError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单个字形失败即拒绝该字体
                raise SpiderFontError("动态字体字形渲染失败") from exc
            vector = glyph.reshape(-1)
            mse = np.mean((self._reference - vector) ** 2, axis=1)
            order = np.argsort(mse)
            best_index, second_index = int(order[0]), int(order[1])
            best_mse, second_mse = float(mse[best_index]), float(mse[second_index])
            if best_mse > _MAX_BEST_MSE or best_mse >= second_mse * _MAX_SECOND_RATIO:
                raise SpiderFontError(
                    "动态字体存在无法可靠识别的字形（最佳模板距离超限或与次佳过近）"
                )
            digit = str(best_index)
            if char in recognised:
                raise SpiderFontError("动态字体出现重复私用区码点")
            recognised[char] = digit
        if len(recognised) != 10 or set(recognised.values()) != set("0123456789"):
            raise SpiderFontError(
                f"动态字体映射不完整：期望 10 个 0-9 字形，实际识别 {len(recognised)} 个"
            )
        self._mapping = recognised

    @property
    def mapping_size(self) -> int:
        """返回已识别的私用区码点数量，供无敏感值的日志使用。"""

        return len(self._mapping)

    @property
    def mapping_signature(self) -> tuple[tuple[str, str], ...]:
        """返回按码点排序的只读映射键，用于候选去重而不暴露可变内部字典。"""

        return tuple(sorted(self._mapping.items()))

    def decode_text(self, value: str, *, strict: bool = False) -> str:
        """把字符串中的私用区数字字符替换为真实数字。

        ``strict=True`` 用于访客数、转化率等必填字段：遇到任何未知私用区字符
        都抛错，防止带着伪装字符写入数据库；``strict=False`` 用于保留全量原始
        观测，仅替换已识别的数字字符，其它普通文字保持不变。
        """

        if not isinstance(value, str):
            return value
        result = []
        unknown = 0
        for char in value:
            mapped = self._mapping.get(char)
            if mapped is not None:
                result.append(mapped)
            elif _PUA_START <= ord(char) <= _PUA_END:
                unknown += 1
                result.append(char)
            else:
                result.append(char)
        if strict and unknown:
            raise SpiderFontError(f"动态字体文本含 {unknown} 个未映射私用区字符")
        return "".join(result)

    def is_private_char(self, char: str) -> bool:
        """判断单个字符是否属于 Unicode 私用区。"""

        return len(char) == 1 and _PUA_START <= ord(char) <= _PUA_END
