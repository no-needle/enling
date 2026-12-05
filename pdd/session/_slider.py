# -*- coding: utf-8 -*-
"""拼多多登录页「请向右滑块完成拼图」的自动通过。

为什么单独一个模块
------------------
滑块只在风控要求时才弹：点「获取验证码」次数多了、换设备登录、异地登录都会弹。
一旦弹出来，短信根本发不出去（请求被拦在滑块之前），整条登录链就卡死在这里。
``_shop_browser._slider_visible`` 以前只做检测、然后交回人工，现在接上
``common.captcha`` 自动过。

拼多多滑块的结构（2026-12-05 用 ``pdd/.tmp/probe_slider_*.py`` 探针确认）
------------------------------------------------------------------------
- **不是腾讯 tcaptcha**：页面上没有 iframe，图片全是内嵌 ``data:image``；
- 背景图：``<img>`` 内嵌 base64，图片实际约 320px 宽、CSS 显示约 272px；
- 拖拽手柄：``.slide-button``；
- 缺口：一块灰色（``#969696`` 上下）的凹陷，与左侧滑块同尺寸。

因为只有**一张**背景图（不是「干净底图 + 独立拼图块」那种双图），所以用
``common.captcha.solve_gap_slider``（单背景图找缺口 → 拟人拖动），
而不是腾讯那套 ``solve_tencent_slider_with_jfbym``。

依赖
----
- ``common.captcha``：缺口定位与拟人拖拽轨迹。**只读复用，不改公共包**。
- ``playwright``：page / locator 操作；异常统一按 ``Error`` 捕获后降级人工。
"""

from __future__ import annotations

# logging：记录每次尝试的结果，排查风控时按「步骤:」前缀过滤。
import logging

# playwright：页面元素定位与可见性判断。这里只用到 Error 做降级捕获。
from playwright.sync_api import Error as BrowserError

__all__ = ["slider_visible", "solve_slider"]

logger = logging.getLogger(__name__)

# 滑块提示文案：拼多多在拖拽条上方显示这句。用它判断「当前是否在滑块页」，
# 比找 class 稳（class 名随前端构建变化）。
_SLIDER_HINT = "请向右滑块完成拼图"

# 拖拽手柄的候选选择器，按实测命中率排序。
_SLIDER_HANDLES = (".slide-button", ".slider-button", "[class*='slide-btn']")

# 背景图最小宽度：拼多多的拼图背景图 CSS 宽约 272px，小于 200 的多半是图标。
_MIN_BG_WIDTH = 200


def slider_visible(page) -> bool:
    """页面上是否弹着「请向右滑块完成拼图」。

    真 Playwright 的 ``count()`` 返回 int；单测里的 Mock 返回 Mock，用类型判断兜住。
    """
    try:
        hits = page.get_by_text(_SLIDER_HINT).count()
    except BrowserError:
        return False
    return isinstance(hits, int) and hits > 0


def _slider_background(page):
    """找滑块背景图：内嵌 ``data:image`` 里 CSS 宽度最大的那张。

    拼多多把「背景图」和「拼图块」都内嵌成 data URI，靠宽度区分：
    背景图 ~272px，拼图块 ~50px。取最大的那张。
    """
    try:
        images = page.locator('img[src^="data:image"]')
        count = images.count()
    except BrowserError:
        return None
    if not isinstance(count, int) or count <= 0:
        return None
    best, best_width = None, 0.0
    for index in range(count):
        item = images.nth(index)
        try:
            box = item.bounding_box()
        except BrowserError:
            continue
        if not box:
            continue
        width = float(box.get("width") or 0)
        if width > best_width:
            best, best_width = item, width
    return best if best_width >= _MIN_BG_WIDTH else None


def _slider_handle(page):
    """找拖拽手柄（``.slide-button``）。"""
    for selector in _SLIDER_HANDLES:
        try:
            locator = page.locator(selector)
            if locator.count():
                return locator.first
        except BrowserError:
            continue
    return None


def solve_slider(page, *, retry: int = 3) -> dict:
    """自动过拼多多滑块，返回 ``{ok, dx, reason, ...}``。

    ``ok`` 以「滑块提示是否消失」为准，不以 ``solve_gap_slider`` 是否正常返回为准——
    缺口找偏了它也会正常返回，但页面上滑块还在。

    :param retry: 缺口定位 + 拖动的重试次数。``common.captcha`` 每次会重新截图，
        重试一次往往就能纠正「截到动画中间帧」导致的偏差。
    """
    from common.captcha import SliderCaptchaError, solve_gap_slider

    background = _slider_background(page)
    handle = _slider_handle(page)
    if background is None or handle is None:
        logger.warning(
            "步骤:滑块元素缺失 background=%s handle=%s",
            background is not None,
            handle is not None,
        )
        return {"ok": False, "reason": "找不到滑块背景图或拖拽手柄"}

    try:
        detail = solve_gap_slider(
            page,
            background=background,
            drag_target=handle,
            retry=retry,
            # 以背景图是否消失作为「过了」的判据：验证成功后拼图区域会卸掉。
            still_visible=background,
        )
    except SliderCaptchaError as exc:
        logger.warning("步骤:滑块重试耗尽 %s", exc)
        return {"ok": False, "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 — 任何异常都降级人工，不阻断登录
        logger.warning("步骤:滑块异常 %s: %s", type(exc).__name__, exc)
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}

    passed = not slider_visible(page)
    logger.info(
        "步骤:滑块拖动完成 dx=%s scale=%s attempt=%s passed=%s",
        detail.get("dx"),
        detail.get("scale"),
        detail.get("attempt"),
        passed,
    )
    return {"ok": passed, **detail}
