# -*- coding: utf-8 -*-
"""抖店登录页：手机号 + 短信验证码（对照影刀 process34 / process61）。

步骤（进商家主页之前全部做完）
----
1. 若已有 ``sessionid`` 且 URL 不像登录页 → 跳过
2. 轮询切到「手机登录」（扫码态点切换；未选中则点「手机登录」）
3. 勾选「登录即同意」→ 填手机号 → 点「发送验证码」
4. 若出现滑块/图形验证码 → ``human_gate`` **等人处理**（禁止打码平台）
5. ``common.sms.wait_sms_code`` 轮询 MySQL 接码表（多平台公共）
6. 填验证码 → 点「登录」
7. 若出现「请选择店铺」弹窗且传入 ``shop`` → ``select_account_shop``
   （对照影刀 process36 / process61：填码点登录后、进账户主页前选店）

手机号来源：参数 ``phone`` > ``DOUDIAN_LOGIN_PHONE``。
开关：``DOUDIAN_PHONE_LOGIN``（默认有手机号即开；``0`` 关闭）。
``shop``：任务 ``shop`` / ``销售店铺``；无店名则跳过选店，交给后续顶栏校验。

选择器
------
对齐影刀 selectorsV2 稳定属性（``name=mobile`` / ``mobilecaptcha`` /
``account-center-code-captcha`` 等），避免依赖带 hash 的 CSS module 类名。

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读手机号与开关。
import os

# time：切 Tab / 发送后短等。
import time

# typing：Playwright page / 摘要。
from typing import Any

from common.runlog import get_logger

from .login import BrowserLoginError, cookies_indicate_logged_in, url_looks_like_login
# 接码轮询：公共包，其他平台登录也可复用
from common.sms import SmsCodeError, wait_sms_code

__all__ = [
    "resolve_login_phone",
    "phone_login_enabled",
    "login_form_visible",
    "ensure_phone_sms_login",
]

# —— Playwright 选择器（对照影刀 UI 语义）——
_SEL_MOBILE_INPUT = (
    'input[name="mobile"], '
    'input[placeholder="手机号码"], '
    'input[title="手机号码"]'
)
_SEL_CODE_INPUT = (
    'input[name="mobilecaptcha"], '
    "#ecomLoginForm-account-center-code-input, "
    'input[placeholder="验证码"], '
    'input[title="验证码"]'
)
_SEL_SEND_CODE = (
    ".account-center-code-captcha, "
    'div.account-center-code-captcha:has-text("发送验证码")'
)
_SEL_LOGIN_BTN = (
    "button.account-center-action-button, "
    ".account-center-submit button, "
    'button:has-text("登录")'
)
_SEL_PHONE_TAB = (
    ".account-center-switch-button.switch-switch.mobile, "
    'div.account-center-switch-button:has-text("手机登录")'
)
_SEL_QR_HINT = 'div.daren-login-container--header:has-text("扫码登录"), text=扫码登录'
_SEL_SWITCHER = '[class*="login-switcher"]'
_SEL_AGREE = (
    "input.auxo-checkbox-input, "
    'label.auxo-checkbox-wrapper input[type="checkbox"], '
    '.index_checkGroup__APFcZ input[type="checkbox"]'
)
_SEL_SLIDER = (
    "#ecomLoginForm-slide-container, "
    "#captcha_container, "
    "#vc_captcha_box, "
    ".vc-captcha-verify"
)


def resolve_login_phone(phone: str | None = None) -> str:
    """参数优先，否则 ``DOUDIAN_LOGIN_PHONE``。"""
    return (phone or os.getenv("DOUDIAN_LOGIN_PHONE") or "").strip()


def phone_login_enabled(*, phone: str | None = None) -> bool:
    """是否自动走手机号登录。有手机号默认开；``DOUDIAN_PHONE_LOGIN=0`` 关。"""
    raw = (os.getenv("DOUDIAN_PHONE_LOGIN") or "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return bool(resolve_login_phone(phone))
    return bool(resolve_login_phone(phone))


def login_form_visible(page: Any, *, timeout_ms: int = 1500) -> bool:
    """登录表单是否可见（手机号框或验证码框）。"""
    for sel in (_SEL_MOBILE_INPUT, _SEL_CODE_INPUT, "#ecomLoginForm"):
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=timeout_ms):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _visible(page: Any, selector: str, *, timeout_ms: int = 1200) -> bool:
    try:
        return bool(page.locator(selector).first.is_visible(timeout=timeout_ms))
    except Exception:  # noqa: BLE001
        return False


def _click_first(page: Any, selector: str, *, timeout_ms: int = 5000) -> bool:
    try:
        page.locator(selector).first.click(timeout=timeout_ms)
        return True
    except Exception:  # noqa: BLE001
        return False


def _fill_first(page: Any, selector: str, text: str, *, timeout_ms: int = 8000) -> bool:
    try:
        loc = page.locator(selector).first
        loc.click(timeout=timeout_ms)
        loc.fill("")
        loc.fill(str(text))
        return True
    except Exception:  # noqa: BLE001
        return False


def _check_agree(page: Any) -> None:
    """勾选协议；已勾选则跳过。"""
    try:
        box = page.locator(_SEL_AGREE).first
        if not box.count():
            return
        # 有的是隐藏 input，点 label 更稳
        try:
            if box.is_checked(timeout=800):
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            box.check(force=True, timeout=3000)
            return
        except Exception:  # noqa: BLE001
            pass
        _click_first(page, "label.auxo-checkbox-wrapper", timeout_ms=3000)
    except Exception:  # noqa: BLE001
        return


def _switch_to_phone_tab(page: Any, *, rounds: int = 3) -> None:
    """对齐 process34：扫码 → 切换；未选中手机登录 → 点击。"""
    for _ in range(max(1, rounds)):
        if _visible(page, _SEL_MOBILE_INPUT, timeout_ms=1500):
            return
        if _visible(page, _SEL_QR_HINT, timeout_ms=800):
            _click_first(page, _SEL_SWITCHER, timeout_ms=3000)
            time.sleep(1.0)
            continue
        if _visible(page, _SEL_PHONE_TAB, timeout_ms=800):
            # 已是选中态也可能匹配到；再点一次无害
            _click_first(page, _SEL_PHONE_TAB, timeout_ms=3000)
            time.sleep(0.8)
            if _visible(page, _SEL_MOBILE_INPUT, timeout_ms=1500):
                return
            continue
        # 「商家」Tab（部分入口）
        if _visible(page, 'text="商家"', timeout_ms=500):
            _click_first(page, 'text="商家"', timeout_ms=2000)
            time.sleep(0.8)
            continue
        time.sleep(0.5)


def _maybe_wait_slider(page: Any) -> None:
    """发送验证码后若出现**真滑块**再等人；短信「发送验证码」钮不算滑块。

    随后才会走 ``common.sms.wait_sms_code`` 查 MySQL 短信码（对照影刀 process37）。
    """
    # 只认滑块容器，避免 account-center-code-captcha / 「验证码」文案误判
    if not _visible(page, _SEL_SLIDER, timeout_ms=2500):
        return
    from ..publish.human_gate import ensure_page_no_captcha

    ensure_page_no_captcha(page, stage="登录发送验证码")


def ensure_phone_sms_login(
    page: Any,
    *,
    phone: str | None = None,
    shop: str | None = None,
    cookies: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """在当前页执行一次手机号短信登录，并可在进主页前完成选店。

    ``shop`` 有值时：点「登录」后若出现账户列表弹窗，立刻走 process36
    （``select_account_shop``），再返回给外层轮询等主页 Cookie。

    :return: 摘要（attempted / sent_code / code_filled / account_shop 等）
    :raises BrowserLoginError: 缺手机号、填表失败、接码失败等
    """
    log = get_logger("doudian.browser.phone_login")
    summary: dict[str, Any] = {
        "attempted": False,
        "skipped": False,
        "phone_masked": "",
        "sent_code": False,
        "code_filled": False,
        "clicked_login": False,
        "account_shop": None,
    }

    try:
        current_url = page.url or ""
    except Exception:  # noqa: BLE001
        current_url = ""

    cookie_list = list(cookies or [])
    if cookie_list and cookies_indicate_logged_in(cookie_list) and not url_looks_like_login(
        current_url
    ):
        summary["skipped"] = True
        summary["reason"] = "already-logged-in"
        return summary

    # 已停在「请选择店铺」：不要再填手机号，直接选店（中断续登常见）
    from .shop_switch import account_shop_modal_visible, select_account_shop

    if account_shop_modal_visible(page, timeout_ms=2000):
        target_shop = (shop or "").strip()
        summary["skipped"] = True
        summary["reason"] = "already-on-account-shop-modal"
        log.info(
            "步骤:已在选店弹窗，跳过填号/验证码 shop=%s url=%s",
            target_shop or "-",
            current_url,
        )
        if not target_shop:
            summary["account_shop_error"] = "选店弹窗已出现但未指定 shop"
            return summary
        try:
            summary["account_shop"] = select_account_shop(page, target_shop)
        except BrowserLoginError as shop_exc:
            summary["account_shop_error"] = str(shop_exc)
            log.warning("步骤:选店弹窗点选失败: %s", shop_exc)
        return summary

    mobile = resolve_login_phone(phone)
    if not mobile:
        raise BrowserLoginError(
            "未配置登录手机号。请在 doudian/.env 设置 DOUDIAN_LOGIN_PHONE，"
            "或调用时传入 phone=。"
        )
    if not phone_login_enabled(phone=mobile):
        summary["skipped"] = True
        summary["reason"] = "phone-login-disabled"
        return summary

    summary["attempted"] = True
    summary["phone_masked"] = f"***{mobile[-4:]}" if len(mobile) >= 4 else "***"
    log.info("步骤:手机号登录开始 phone=%s url=%s", summary["phone_masked"], current_url)

    # 登录页可能还在跳转；稍等表单
    deadline = time.time() + 25
    while time.time() < deadline:
        if login_form_visible(page) or url_looks_like_login(page.url or ""):
            break
        time.sleep(0.8)

    _switch_to_phone_tab(page)
    if not _visible(page, _SEL_MOBILE_INPUT, timeout_ms=5000):
        raise BrowserLoginError(
            "未找到手机号输入框。请确认当前页是抖店登录（手机登录 Tab）。"
            f" url={page.url!r}"
        )

    _check_agree(page)
    if not _fill_first(page, _SEL_MOBILE_INPUT, mobile):
        raise BrowserLoginError("填写手机号失败")
    log.info("步骤:已填手机号")

    # 点发送验证码；影刀 delay_after=10，给短信/滑块留时间
    if not _click_first(page, _SEL_SEND_CODE, timeout_ms=8000):
        # 有的文案是「获取验证码」
        if not _click_first(page, 'text="获取验证码"', timeout_ms=3000):
            raise BrowserLoginError("未点到「发送验证码」")
    summary["sent_code"] = True
    log.info("步骤:已点发送验证码，等待滑块/短信")
    time.sleep(2.0)
    _maybe_wait_slider(page)
    # 影刀在点发送后还会再等一段时间再查库
    time.sleep(3.0)

    try:
        code = wait_sms_code(mobile)
    except SmsCodeError as exc:
        raise BrowserLoginError(f"接码失败: {exc}") from exc
    if not code:
        raise BrowserLoginError(
            "未获取到短信验证码。请核对 MYSQL_* 与 sms_verification_code 转发逻辑。"
        )

    if not _fill_first(page, _SEL_CODE_INPUT, code):
        raise BrowserLoginError("填写验证码失败")
    summary["code_filled"] = True
    log.info("步骤:已填验证码 code_len=%s", len(code))

    if _click_first(page, _SEL_LOGIN_BTN, timeout_ms=5000):
        summary["clicked_login"] = True
        log.info("步骤:已点登录")
    else:
        log.warning("步骤:未点到登录按钮，可能已自动提交")
    # 影刀 process61：点登录后再 sleep 1s，再判断「请选择店铺」
    time.sleep(1.5)

    # 进账户主页前的选店（process36）。无 shop 或无弹窗则跳过，外层再 ensure_target_shop。
    target_shop = (shop or "").strip()
    if target_shop and summary["code_filled"]:
        from .shop_switch import select_account_shop

        log.info("步骤:填码后选店(进主页前) shop=%s", target_shop)
        try:
            summary["account_shop"] = select_account_shop(page, target_shop)
        except BrowserLoginError as shop_exc:
            # 列表里没有目标店：记错但不立刻杀整次登录，留给顶栏切店再试
            summary["account_shop_error"] = str(shop_exc)
            log.warning("步骤:填码后选店失败，进主页后顶栏再试: %s", shop_exc)
    return summary
