# -*- coding: utf-8 -*-
"""云码常见 ``type`` 常量（产品 ID，以官网/用户中心为准）。

说明
----
- 通用数英：``10110`` / ``10111``（文档示例）
- 单图滑块截图：``20110``；双图滑块旧：``20111``；缺口类双图：``22222``
- 影刀抖店单图距离：``20225``
- 点选 / 人工：``30100`` / ``30009`` 等

业务侧仍可传任意字符串 type；本模块只提供常用别名，避免魔法数散落。
"""

from __future__ import annotations

# 通用数英（示例见官网 demo / 影刀社区）
COMMON_ALPHA = "10110"
COMMON_ALPHA_5_8 = "10111"

# 滑块
SLIDER_SINGLE_SCREENSHOT = "20110"
SLIDER_DOUBLE = "20111"  # 文档旧双图 type，保留别名
# 云码「滑块缺口类」当前产品 type（slide_image + background_image）
SLIDER_GAP_PAIR = "22222"
# 影刀 activity_jfbym.dy_slider_captcha 默认 type（单图截图距离）
DOUYIN_SLIDER_DISTANCE = "20225"

# 点选
CLICK_SELECT = "30100"
HUMAN_CLICK = "30009"

# 余额查询 type 字段取值（getUserInfoApi）
USER_INFO_SCORE = "score"
