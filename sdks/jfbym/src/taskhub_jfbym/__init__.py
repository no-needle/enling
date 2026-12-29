# -*- coding: utf-8 -*-
"""云码打码平台公共包（https://www.jfbym.com）。

多业务可复用图像验证码识别：通用数英、滑块距离、双图缺口、点选等。
凭据只读 ``JFBYM_TOKEN``（当前应用的 `.env`），禁止把 token 写进代码。

用法::

    from taskhub_jfbym import JfbymClient, types

    client = JfbymClient()
    text = client.recognize(img_bytes, type_id=types.COMMON_ALPHA_5_8)
    # 官方双图（推荐）：拼图块 + 还原背景
    distance = client.recognize_slider_pair_distance(
        slide_image=piece_png, background_image=bg_png
    )

浏览器内截图、拖滑块由各业务包自行驱动；本包只负责 **HTTP 识别**。
"""

from .client import JfbymClient, JfbymError, parse_result_data, to_base64
from .config import JfbymConfigError, load_jfbym_config, require_token
from . import types

__all__ = [
    "JfbymClient",
    "JfbymConfigError",
    "JfbymError",
    "load_jfbym_config",
    "parse_result_data",
    "require_token",
    "to_base64",
    "types",
]
