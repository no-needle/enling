# -*- coding: utf-8 -*-
"""图形验证码公共包。

当前能力
--------
- ``slider_double``：双图缺口——本地 OpenCV 模板匹配 + Playwright 拖动
- ``tcaptcha_slider``：腾讯天御滑块
  - ``solve_tencent_double_slider``：本地算法
  - ``solve_tencent_slider_with_jfbym``：云码双缺口（``22222``→``20225``，对齐抖店）

依赖：``numpy``、``opencv-python-headless``；云码路径另需根 ``.env`` 的 ``JFBYM_TOKEN``。
"""

from .slider_double import (
    SliderCaptchaError,
    build_human_drag_path,
    find_gap_box,
    find_gap_x,
    find_slider_offset,
    human_drag,
    solve_double_slider,
    solve_gap_slider,
)
from .tcaptcha_slider import (
    solve_tencent_double_slider,
    solve_tencent_slider_with_jfbym,
)

__all__ = [
    "SliderCaptchaError",
    "build_human_drag_path",
    "find_gap_box",
    "find_gap_x",
    "find_slider_offset",
    "human_drag",
    "solve_double_slider",
    "solve_gap_slider",
    "solve_tencent_double_slider",
    "solve_tencent_slider_with_jfbym",
]
