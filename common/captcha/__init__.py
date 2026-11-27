# -*- coding: utf-8 -*-
"""本地图形验证码公共包（不接打码平台）。

当前能力
--------
- ``slider_double``：双图缺口滑块——截滑块小图 + 背景大图，OpenCV 模板匹配求位移，
  再用 Playwright 拖动。对照影刀 ``std_slider_double_captcha`` 流程，识别改为本地算法。

依赖：``numpy``、``opencv-python-headless``（见仓库根 ``requirements.txt``）。
"""

from .slider_double import (
    SliderCaptchaError,
    find_gap_box,
    find_gap_x,
    find_slider_offset,
    human_drag,
    solve_double_slider,
    solve_gap_slider,
)
from .tcaptcha_slider import solve_tencent_double_slider

__all__ = [
    "SliderCaptchaError",
    "find_gap_box",
    "find_gap_x",
    "find_slider_offset",
    "human_drag",
    "solve_double_slider",
    "solve_gap_slider",
    "solve_tencent_double_slider",
]
