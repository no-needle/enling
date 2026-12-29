# -*- coding: utf-8 -*-
"""千牛账号密码登录。

对齐 ``2026-12-05-tmall-password-login-design``：密码框账号填 ``account_name``
（影刀 ``fm-login-id``），切 ``password-login-tab-item``；人机复用短信路径的
滑块门。成功标准同短信：进入 ``QnworkbenchHome``。
"""

from __future__ import annotations

# time.monotonic：总超时用单调时钟。
from time import monotonic

# typing：Playwright page。
from typing import Any

# Playwright Error → 可读 BrowserLoginError。
from playwright.sync_api import Error

# taskhub_core.runlog：步骤日志；禁止打印密码明文。
from taskhub_core.runlog import get_logger

# 复用短信模块的 iframe / 等待 / 首页判定 / 滑块，避免平行实现。
from .phone_login import (
    BrowserLoginError,
    _form,
    _maybe_handle_slider,
    _visible,
    _wait_for,
    _wait_until_qianniu_home,
    login_form_visible,
    on_qianniu_homepage,
)

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from taskhub_browser.rpa import rpa_action, rpa_type

# 影刀密码 Tab；与 sms-login-tab-item 对称。
PASSWORD_TAB = (
    "a.password-login-tab-item, "
    ".login-switch-tab a.password-login-tab-item, "
    "a[class*='password-login']"
)
# 密码态账号框（禁止用短信 fm-sms-login-id）。
ACCOUNT = "input[name=fm-login-id], #fm-login-id"
# 密码框：name 优先，type=password 兜底。
PASSWORD = (
    "input[name=fm-login-password], #fm-login-password, "
    "input[type=password]"
)
# 避开短信提交按钮 class sms-login。
LOGIN_BTN = (
    "button.fm-button.fm-submit:not(.sms-login), "
    "button.password-login, "
    "button.fm-button.fm-submit, "
    "button.fm-submit"
)


def _password_ready(form: Any) -> bool:
    return _visible(form, ACCOUNT)


def _click_password_tab(form: Any, *, timeout_ms: int) -> bool:
    if _visible(form, PASSWORD_TAB):
        try:
            rpa_action(form.locator(PASSWORD_TAB).first.click, timeout=timeout_ms)
            return True
        except Exception:  # noqa: BLE001
            pass
    for text in ("密码登录", "账号密码登录"):
        try:
            loc = form.get_by_text(text, exact=True).first
            if loc.is_visible():
                rpa_action(loc.click, timeout=timeout_ms)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _switch_to_password_tab(page: Any, *, deadline: float) -> Any:
    """多轮切到密码登录，直到 ``fm-login-id`` 可见。"""
    last_err = "未切入密码登录"
    while monotonic() < deadline:
        form = _form(page)
        if _password_ready(form):
            return form
        clicked = _click_password_tab(
            form, timeout_ms=max(1, int((deadline - monotonic()) * 1000))
        )
        if clicked:
            page.wait_for_timeout(500)
            form = _form(page)
            if _password_ready(form):
                return form
            last_err = "已点密码登录但仍未出现账号框"
        else:
            last_err = "未找到密码登录入口"
            page.wait_for_timeout(300)
    raise BrowserLoginError(last_err)


def _click_login_button(form: Any, *, timeout_ms: int) -> None:
    if _visible(form, LOGIN_BTN):
        rpa_action(form.locator(LOGIN_BTN).first.click, timeout=timeout_ms)
        return
    rpa_action(form.get_by_role("button", name="登录", exact=True).first.click, timeout=timeout_ms)


def ensure_password_login(
    page: Any,
    *,
    account_name: str,
    password: str,
    timeout_sec: float = 120,
) -> dict[str, Any]:
    """账号密码登录并等待进入工作台。"""
    log = get_logger("tmall.browser.password_login")
    account = (account_name or "").strip()
    secret = password or ""
    if not account:
        raise BrowserLoginError("缺少天猫登录账号名")
    if not str(secret).strip():
        raise BrowserLoginError("缺少天猫登录密码")
    if on_qianniu_homepage(page):
        return {"ok": True, "already_logged_in": True, "method": "password"}
    deadline = monotonic() + float(timeout_sec)

    def remaining_ms() -> int:
        return max(1, int((deadline - monotonic()) * 1000))

    def action_ms(cap: int = 15_000) -> int:
        return max(1, min(int(cap), remaining_ms()))

    try:
        try:
            page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        log.info("步骤:等待千牛登录表单（密码）")
        _wait_for(page, login_form_visible, deadline, "千牛登录表单加载超时")
        form = _switch_to_password_tab(page, deadline=deadline)
        log.info("步骤:已切入密码登录，填写账号")
        rpa_type(form.locator(ACCOUNT).first, account, timeout=action_ms())
        rpa_type(form.locator(PASSWORD).first, secret, timeout=action_ms())
        try:
            page.wait_for_timeout(400)
        except Exception:  # noqa: BLE001
            pass
        # 点登录前再取 form，避免 fill 后 iframe 重建导致点到旧节点。
        form = _form(page)
        _click_login_button(form, timeout_ms=action_ms())
        log.info("步骤:已点击密码登录按钮")
        # 密码提交后 NC「向右滑动验证」可能晚于按钮响应弹出，多等一会再过码。
        _maybe_handle_slider(page, stage="千牛密码登录提交", wait_appear_sec=4.0)
        log.info("步骤:等待进入千牛工作台（稳定判定，防闪断误关页）")
        _wait_until_qianniu_home(page, deadline)
    except BrowserLoginError:
        raise
    except Error as exc:
        raise BrowserLoginError(f"千牛密码登录表单操作失败：{exc}") from None
    return {"ok": True, "already_logged_in": False, "method": "password"}
