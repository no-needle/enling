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
def launch_tmall_page(*, cdp_url=None):
    """在现有自动化 Chrome 默认上下文中打开独立标签。"""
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
        except Error:
            raise BrowserLoginError("无法在自动化 Chrome 打开千牛标签") from None
        try:
            yield page
        finally:
            if not page.is_closed():
                page.close()
