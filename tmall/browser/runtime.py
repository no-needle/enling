"""附着统一自动化 Chrome，任务结束只关闭本次创建的标签。"""

# contextmanager 让调用方通过 with 自动释放 Playwright 连接。
from contextlib import contextmanager

# Playwright 通过调试端口连接现有浏览器。
from playwright.sync_api import Error, sync_playwright

# 复用统一 profile 的 Chrome 启动逻辑和 CDP 解析顺序。
from common.browser import ChromeLaunchError, ensure_automation_chrome_cdp
from common.defaults import resolve_cdp_url

from .phone_login import BrowserLoginError


@contextmanager
def launch_tmall_page(*, cdp_url=None, keep_open: bool = False):
    """在现有自动化 Chrome 默认上下文中打开独立标签。

    ``keep_open=True``：点测登录成功后不关标签，避免「还没看见点登录就被关页」。
    任务调度默认仍关闭本次页签，防止标签堆积。
    """
    url = resolve_cdp_url(cdp_url)
    try:
        ensure_automation_chrome_cdp(url)
    except ChromeLaunchError:
        raise BrowserLoginError("无法启动或连接自动化 Chrome，请检查 CDP 配置") from None
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(url)
            if not browser.contexts:
                raise BrowserLoginError("自动化 Chrome 缺少默认浏览器上下文")
            page = browser.contexts[0].new_page()
            try:
                page.bring_to_front()
            except Error:
                pass
        except Error:
            raise BrowserLoginError("无法在自动化 Chrome 打开千牛标签") from None
        try:
            yield page
        finally:
            if keep_open:
                return
            if not page.is_closed():
                page.close()
