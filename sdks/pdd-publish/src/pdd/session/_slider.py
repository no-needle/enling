"""拼多多店铺登录验证检测。人工处理前停止发码，避免重复请求。"""

# playwright：页面元素定位与可见性判断。这里只用到 Error 做降级捕获。
from playwright.sync_api import Error as BrowserError

__all__ = ["slider_visible", "solve_slider"]
_SLIDER_HINT = "请向右滑块完成拼图"


def slider_visible(page) -> bool:
    """页面上是否弹着「请向右滑块完成拼图」。

    真 Playwright 的 ``count()`` 返回 int；单测里的 Mock 返回 Mock，用类型判断兜住。
    """
    try:
        hits = page.get_by_text(_SLIDER_HINT).count()
    except BrowserError:
        return False
    return isinstance(hits, int) and hits > 0


def solve_slider(page, *, retry: int = 3) -> dict:
    """旧接口保留失败回执，调用方应暂停并提示操作人。"""
    return {"ok": False, "reason": "slider_required"}
