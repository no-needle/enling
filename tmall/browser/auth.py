# -*- coding: utf-8 -*-
"""打开工作台并复用已登录的浏览器会话；支持密码或短信登录。

设计取舍
--------
- 入口 URL 本身含 ``QnworkbenchHome``：页面先落地工作台 path，登录 iframe
  稍后才挂上。若此时用「URL 对 + 表单不可见」会**误判 already_logged_in**，
  立刻关页并导出无效 Cookie → 类目接口 ``sessionExpired``。
- 因此：先等登录表单出现；只有表单一直不出现时才做稳定工作台判定。
"""

# os：读 TMALL_LOGIN_URL。
import os

# time.monotonic：加载等待截止时间。
from time import monotonic

# Playwright 导航/超时异常。
from playwright.sync_api import Error

# common.runlog：标明走「已登录跳过」还是账密/短信。
from common.runlog import get_logger

# 短信路径与共用页面判定。
from .phone_login import (
    BrowserLoginError,
    LOGIN_URL,
    _wait_for,
    _wait_until_qianniu_home,
    ensure_phone_sms_login,
    login_form_visible,
    on_qianniu_homepage,
    poll_sms_code,
)

# 密码路径（有 password 时优先）。
from .password_login import ensure_password_login

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from common.browser.rpa import rpa_action


def open_login_page(page, url=None):
    """按配置打开工作台入口，允许网站正常跳转到登录页。"""
    try:
        rpa_action(page.goto,
            url or os.getenv("TMALL_LOGIN_URL") or LOGIN_URL,
            wait_until="domcontentloaded",
            timeout=30_000,
        )
    except Error:
        raise BrowserLoginError("打开千牛工作台失败") from None


def _wait_login_form_or_give_up(page, *, boot_sec: float = 8.0) -> bool:
    """打开入口后优先等登录表单；返回是否已看见表单。

    知识点：不在 boot 窗口内用 ``on_qianniu_homepage`` 短切成功，
    避免 iframe 未挂载时的假「已登录」。
    """
    boot_deadline = monotonic() + max(1.0, float(boot_sec))
    while monotonic() < boot_deadline:
        if login_form_visible(page):
            return True
        page.wait_for_timeout(200)
    return login_form_visible(page)


def ensure_login(
    page,
    *,
    phone=None,
    account_name=None,
    password=None,
    timeout_sec=600,
    wait_sms_code=poll_sms_code,
    force_login: bool = False,
):
    """有密码走密码登录，否则短信；仅稳定确认在工作台时才跳过。

    ``force_login=True``：忽略已登录短切，强制账密/短信（探活失败后重登用）。
    """
    log = get_logger("tmall.browser.auth")
    deadline = monotonic() + float(timeout_sec)

    # 新标签约 blank：始终打开入口，避免沿用上下文里过期 Cookie 的错觉。
    open_login_page(page)

    if not force_login:
        saw_form = _wait_login_form_or_give_up(page, boot_sec=8.0)
        if not saw_form:
            # 表单一直未出：才尝试「真已登录」稳定判定。
            log.info("步骤:boot 窗口未见登录表单，尝试稳定工作台判定")
            try:
                remain = max(3.0, min(12.0, deadline - monotonic()))
                _wait_until_qianniu_home(
                    page,
                    monotonic() + remain,
                    stable_ms=1600,
                    settle_ms=400,
                )
                log.info("步骤:稳定确认已在工作台，跳过登录")
                return {"ok": True, "already_logged_in": True}
            except BrowserLoginError:
                log.info("步骤:工作台未稳定，继续等待登录表单")
                _wait_for(
                    page,
                    login_form_visible,
                    deadline,
                    "千牛登录表单加载超时",
                )
        else:
            log.info("步骤:已出现登录表单，开始凭证登录")
    else:
        # force_login：只短等表单。千牛若已登录，表单不会再出——空等 600s 会卡死任务。
        log.info("步骤:force_login，短等登录表单（已登录则快速失败）")
        saw_form = _wait_login_form_or_give_up(page, boot_sec=8.0)
        if not saw_form:
            try:
                _wait_until_qianniu_home(
                    page,
                    monotonic() + 6.0,
                    stable_ms=1200,
                    settle_ms=300,
                )
            except BrowserLoginError:
                pass
            else:
                raise BrowserLoginError(
                    "force_login 时千牛已在工作台（无登录表单）。"
                    "发布站探活失败应走 sell.publish SSO/沉降，而不是再等千牛登录框"
                )
            _wait_for(
                page,
                login_form_visible,
                min(deadline, monotonic() + 30.0),
                "千牛登录表单加载超时（force_login）",
            )

    secret = (password or "").strip()
    account = (account_name or "").strip()
    mobile = (phone or "").strip()
    remain = max(0.0, deadline - monotonic())

    if secret:
        if not account:
            raise BrowserLoginError("密码登录缺少账号名（account_name）")
        # 有明文密码优先账号密码登录；不要因为同时有手机号就走短信。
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
