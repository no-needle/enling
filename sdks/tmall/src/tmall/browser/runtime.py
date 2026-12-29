"""复用统一自动化 Chrome 与单个天猫标签，任务结束仅释放 Playwright 连接。"""

# contextmanager 在退出 with 时释放 Playwright，urlsplit 只按域名判断标签归属。
from contextlib import contextmanager
from urllib.parse import urlsplit

# Playwright 通过调试端口获取现有页签句柄。
from playwright.sync_api import Error, sync_playwright

# 与抖店/蜂鸟同一入口：探测统一 CDP，必要时拉起共享自动化 profile。
from taskhub_browser.launch import (
    ChromeLaunchError,
    chrome_profile_locked,
    ensure_automation_chrome_cdp,
    probe_cdp,
)
from taskhub_browser.profile_sync import automation_user_data_dir
from taskhub_core.defaults import resolve_cdp_url

from .phone_login import BrowserLoginError

_TMALL_HOSTS = {"myseller.taobao.com", "sell.publish.tmall.com", "login.tmall.com"}


def _tmall_pages(context):
    return [
        page for page in context.pages
        if not page.is_closed() and urlsplit(page.url).hostname in _TMALL_HOSTS
    ]


def _close_extra_tmall_pages(context, keep):
    # 统一 Chrome 也承载其它平台，只整理天猫页签。
    for page in _tmall_pages(context):
        if page is not keep:
            page.close()


def _select_tmall_page(context):
    candidates = _tmall_pages(context)
    if candidates:
        # 优先用千牛工作台，发布页或登录页也可以重新导航到工作台入口。
        page = next(
            (item for item in candidates if urlsplit(item.url).hostname == "myseller.taobao.com"),
            candidates[0],
        )
        _close_extra_tmall_pages(context, page)
        return page
    for page in context.pages:
        if not page.is_closed() and page.url == "about:blank":
            return page
    return context.new_page()


def _ensure_tmall_browser(url):
    """对齐抖店：已有 CDP 直接复用；否则启动 ``.chrome_automation_profile``。"""
    if probe_cdp(url):
        return
    profile = automation_user_data_dir().resolve()
    if chrome_profile_locked(profile):
        if probe_cdp(url):
            return
        raise BrowserLoginError(
            f"自动化 Chrome 目录已被占用，无法连接统一 CDP：{url}，目录：{profile}"
        )
    try:
        # 与 DoudianPublishBrowser / 蜂鸟换票同一启动链，共享 Chrome 查找与注册表兜底。
        ensure_automation_chrome_cdp(url)
    except (ChromeLaunchError, OSError) as exc:
        raise BrowserLoginError(
            f"天猫自动化 Chrome 启动失败，目录：{profile}。{exc}"
        ) from exc


@contextmanager
def launch_tmall_page(*, cdp_url=None, keep_open: bool = False):
    """附着已有 Chrome 并复用一个天猫标签。keep_open 保留以兼容旧 CLI 调用。"""
    url = resolve_cdp_url(cdp_url)
    _ensure_tmall_browser(url)
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(url)
            if not browser.contexts:
                raise BrowserLoginError("自动化 Chrome 缺少默认浏览器上下文")
            context = browser.contexts[0]
            page = _select_tmall_page(context)
            try:
                page.bring_to_front()
            except Error:
                pass
        except Error:
            raise BrowserLoginError("无法获取千牛标签") from None
        try:
            yield page
        finally:
            # 登录跳转有时另开天猫标签。任务异常也保留一个可供下次复用的页签。
            try:
                candidates = _tmall_pages(context)
                keep = page if page in candidates else next(iter(candidates), page)
                _close_extra_tmall_pages(context, keep)
            except Error:
                # Chrome 若已被外部关闭，清理失败不能覆盖原任务异常。
                pass
