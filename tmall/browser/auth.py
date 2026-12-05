"""打开工作台并复用已登录的浏览器会话。"""

import os  # getenv 读取业务包中的可选登录地址。
from time import monotonic  # 使用单调时钟限制加载等待。

# Playwright 的基础异常覆盖导航失败和超时。
from playwright.sync_api import Error

# 复用短信登录模块中的页面判定和等待逻辑。
from .phone_login import (
    BrowserLoginError, LOGIN_URL, _wait_for, ensure_phone_sms_login,
    login_form_visible, on_qianniu_homepage, poll_sms_code,
)


def open_login_page(page, url=None):
    """按配置打开工作台入口，允许网站正常跳转到登录页。"""
    try:
        page.goto(url or os.getenv("TMALL_LOGIN_URL") or LOGIN_URL, wait_until="load", timeout=30_000)
    except Error:
        raise BrowserLoginError("打开千牛工作台失败") from None


def ensure_login(page, *, phone, timeout_sec=600, wait_sms_code=poll_sms_code):
    """等待页面进入可判定状态，已有会话时不发送短信。"""
    if not on_qianniu_homepage(page):
        open_login_page(page)
    deadline = monotonic() + timeout_sec
    _wait_for(
        page, lambda current: login_form_visible(current) or on_qianniu_homepage(current),
        deadline, "千牛工作台及登录表单均未加载",
    )
    if on_qianniu_homepage(page):
        return {"ok": True, "already_logged_in": True}
    return ensure_phone_sms_login(
        page, phone=phone, timeout_sec=max(0, deadline - monotonic()), wait_sms_code=wait_sms_code,
    )
