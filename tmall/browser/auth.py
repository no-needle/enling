"""打开工作台并复用已登录的浏览器会话；支持密码或短信登录。"""

# os：读 TMALL_LOGIN_URL。
import os
# time.monotonic：加载等待截止时间。
from time import monotonic

# Playwright 导航/超时异常。
from playwright.sync_api import Error

# 短信路径与共用页面判定。
from .phone_login import (
    BrowserLoginError,
    LOGIN_URL,
    _wait_for,
    ensure_phone_sms_login,
    login_form_visible,
    on_qianniu_homepage,
    poll_sms_code,
)
# 密码路径（有 password 时优先）。
from .password_login import ensure_password_login


def open_login_page(page, url=None):
    """按配置打开工作台入口，允许网站正常跳转到登录页。"""
    try:
        page.goto(
            url or os.getenv("TMALL_LOGIN_URL") or LOGIN_URL,
            wait_until="load",
            timeout=30_000,
        )
    except Error:
        raise BrowserLoginError("打开千牛工作台失败") from None


def ensure_login(
    page,
    *,
    phone=None,
    account_name=None,
    password=None,
    timeout_sec=600,
    wait_sms_code=poll_sms_code,
):
    """已有会话则跳过；有密码走密码登录，否则短信（需手机号）。"""
    if not on_qianniu_homepage(page):
        open_login_page(page)
    deadline = monotonic() + timeout_sec
    _wait_for(
        page,
        lambda current: login_form_visible(current) or on_qianniu_homepage(current),
        deadline,
        "千牛工作台及登录表单均未加载",
    )
    if on_qianniu_homepage(page):
        return {"ok": True, "already_logged_in": True}

    secret = (password or "").strip()
    account = (account_name or "").strip()
    mobile = (phone or "").strip()
    remain = max(0, deadline - monotonic())

    if secret:
        if not account:
            raise BrowserLoginError("密码登录缺少账号名（account_name）")
        return ensure_password_login(
            page,
            account_name=account,
            password=secret,
            timeout_sec=remain,
        )

    if not mobile:
        raise BrowserLoginError("缺少天猫登录密码或手机号")
    result = ensure_phone_sms_login(
        page,
        phone=mobile,
        timeout_sec=remain,
        wait_sms_code=wait_sms_code,
    )
    return {**result, "method": "sms"}
