# -*- coding: utf-8 -*-
"""打开工作台并复用已登录的浏览器会话；支持密码或短信登录。

设计取舍
--------
- 入口 URL 本身含 ``QnworkbenchHome``：页面可能先落地工作台 path，登录 iframe
  稍后才挂上。若只用「URL 对 + 单次表单不可见」会**误判 already_logged_in**，
  立刻关页并导出无效 Cookie → 类目接口 ``sessionExpired``。
- 对齐抖店：打开入口后**优先**做稳定工作台判定（连续多次无表单 + 回刷确认）；
  表单一旦出现或稳判失败，再走账密/短信。避免每单必重登。
"""

# os：读 TMALL_LOGIN_URL / TMALL_LOGIN_REUSE_SEC。
import os

# time.monotonic：加载等待截止时间。
from time import monotonic

# Playwright 导航/超时异常。
from playwright.sync_api import Error

# taskhub_core.runlog：标明走「已登录跳过」还是账密/短信。
from taskhub_core.runlog import get_logger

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
from taskhub_browser.rpa import rpa_action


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


def _reuse_boot_sec() -> float:
    """复用登录态探测窗口（秒）。环境变量 ``TMALL_LOGIN_REUSE_SEC``，默认 8。"""
    raw = (os.getenv("TMALL_LOGIN_REUSE_SEC") or "").strip()
    if not raw:
        return 8.0
    try:
        return max(2.0, float(raw))
    except ValueError:
        return 8.0


def _wait_login_form_or_give_up(page, *, boot_sec: float = 8.0) -> bool:
    """打开入口后等登录表单；返回是否已看见表单（``force_login`` 仍用）。"""
    boot_deadline = monotonic() + max(1.0, float(boot_sec))
    while monotonic() < boot_deadline:
        if login_form_visible(page):
            return True
        page.wait_for_timeout(200)
    return login_form_visible(page)


def _try_reuse_logged_in_session(page, *, timeout_sec: float = 8.0) -> bool:
    """对齐抖店：先稳判已在工作台，成功则跳过凭证登录。

    规则（同时满足才复用）
    --------------------
    1. 探测窗内**未出现**登录表单（表单一出立即放弃复用，防 iframe 晚挂载假成功）
    2. ``on_qianniu_homepage`` 连续多次为真（与 ``_wait_until_qianniu_home`` 同量级）
    3. 回刷入口后仍无表单且仍在工作台（确认 Cookie 真正生效）

    返回 True = 可跳过账密/短信；False = 需走凭证登录。
    """
    log = get_logger("tmall.browser.auth")
    deadline = monotonic() + max(2.0, float(timeout_sec))
    # 给跳转 / iframe 一点挂载时间，避免空白页误开复用 streak。
    try:
        page.wait_for_timeout(500)
    except Exception:  # noqa: BLE001
        pass
    if login_form_visible(page):
        log.info("步骤:复用探测见登录表单，不跳过凭证登录")
        return False

    need = max(3, int(1600 / 200))
    streak = 0
    while monotonic() < deadline:
        if login_form_visible(page):
            log.info("步骤:复用探测中途出现登录表单，改为凭证登录")
            return False
        if on_qianniu_homepage(page):
            streak += 1
            if streak >= need:
                log.info("步骤:工作台复用 streak=%s，回刷确认", streak)
                try:
                    rpa_action(
                        page.goto,
                        LOGIN_URL,
                        wait_until="domcontentloaded",
                        timeout=max(
                            5_000, int((deadline - monotonic()) * 1000)
                        ),
                    )
                except Error:
                    log.info("步骤:复用回刷失败，改为凭证登录")
                    return False
                try:
                    page.wait_for_timeout(800)
                except Exception:  # noqa: BLE001
                    pass
                if login_form_visible(page) or not on_qianniu_homepage(page):
                    log.info("步骤:复用回刷后仍见表单/离开工作台，改为凭证登录")
                    return False
                return True
        else:
            streak = 0
        try:
            page.wait_for_timeout(200)
        except Exception:  # noqa: BLE001
            break
    log.info("步骤:复用探测超时未稳定工作台，改为凭证登录")
    return False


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
    """有密码走密码登录，否则短信；已登录工作台则跳过（对齐抖店）。

    ``force_login=True``：忽略已登录短切，强制账密/短信（探活失败后重登用）。
    """
    log = get_logger("tmall.browser.auth")
    deadline = monotonic() + float(timeout_sec)

    # 新标签约 blank：始终打开入口，再判定复用或重登。
    open_login_page(page)

    if not force_login:
        # 优先复用：稳定工作台 + 无登录表单；失败再凭证登录。
        log.info("步骤:优先尝试复用千牛登录态")
        if _try_reuse_logged_in_session(page, timeout_sec=_reuse_boot_sec()):
            log.info("步骤:稳定确认已在工作台，跳过登录")
            return {"ok": True, "already_logged_in": True}
        if not login_form_visible(page):
            log.info("步骤:等待登录表单出现")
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
