# -*- coding: utf-8 -*-
"""抖店登录页：手机号 + 短信验证码（对照影刀 process34 / process61）。

步骤（进商家主页之前全部做完）
----
1. 若已有 ``sessionid`` 且 URL 不像登录页 → 跳过
2. 轮询切到「手机登录」（扫码态点切换；未选中则点「手机登录」）
3. 勾选「登录即同意」→ 填手机号 → 点「发送验证码」
4. 若出现滑块/图形验证码 → ``human_gate`` 统一云码自动过，失败再等人
5. 按 ``DOUDIAN_SMS_PROVIDER`` / ``sms_provider`` 接码（默认 ``mysql`` 查库；
   ``fnyunhao`` 则先蜂鸟换票，再取「点击发送之后最早一条」）
6. 填验证码 → 点「登录」
7. 若出现「请选择店铺」弹窗且传入 ``shop`` → ``select_account_shop``
   （对照影刀 process36 / process61：填码点登录后、进账户主页前选店）

手机号来源：参数 ``phone`` > ``DOUDIAN_LOGIN_PHONE``。
开关：``DOUDIAN_PHONE_LOGIN``（默认有手机号即开；``0`` 关闭）。
接码来源：参数 ``sms_provider`` > ``DOUDIAN_SMS_PROVIDER`` > ``mysql``。
``shop``：任务 ``shop`` / ``销售店铺``；无店名则跳过选店，交给后续顶栏校验。

选择器
------
对齐影刀 selectorsV2 稳定属性（``name=mobile`` / ``mobilecaptcha`` /
``account-center-code-captcha`` 等），避免依赖带 hash 的 CSS module 类名。

标准库 / 第三方
--------------
"""

from __future__ import annotations

# datetime：蜂鸟路径记「点击发送」时刻，筛 time>=sent_at。
from datetime import datetime

# os：读手机号与开关。
import os

# time：切 Tab / 发送后短等。
import time

# typing：Playwright page / 摘要。
from typing import Any

from common.runlog import get_logger

from .login import BrowserLoginError, cookies_indicate_logged_in, url_looks_like_login
# 接码：默认 MySQL；可选蜂鸟（业务侧 wait_login_sms_code，不改 common 签名）
from .sms_code import SmsCodeError, resolve_sms_provider, wait_login_sms_code

__all__ = [
    "resolve_login_phone",
    "phone_login_enabled",
    "login_form_visible",
    "login_controls_ready",
    "ensure_phone_sms_login",
]

# —— Playwright 选择器（对照影刀 UI 语义 / selectorsV2）——
# 影刀「手机输入框」落在 #ecomLoginForm / account-center-sdk-container 内；
# 默认常先出「扫码登录」，需点 login-switcher 才露出表单，再点「手机登录」Tab。
_SEL_LOGIN_SHELL = (
    "#ecomLoginForm, "
    ".ecomLoginForm, "
    "[class*='ecomLoginForm'], "
    ".account-center-sdk-container, "
    ".daren-login-container, "
    ".loginEntryContainer"
)
_SEL_MOBILE_INPUT = (
    "#ecomLoginForm input[name='mobile'], "
    ".ecomLoginForm input[name='mobile'], "
    ".account-center-sdk-container input[name='mobile'], "
    "section.account-center-sdk-container input[name='mobile'], "
    'input[name="mobile"], '
    'input[autocomplete="tel"], '
    'input[type="tel"], '
    'input[placeholder*="手机号"], '
    'input[placeholder*="手机"], '
    'input[placeholder="手机号码"], '
    'input[title="手机号码"], '
    'input[title*="手机"]'
)
_SEL_CODE_INPUT = (
    'input[name="mobilecaptcha"], '
    "#ecomLoginForm-account-center-code-input, "
    'input[placeholder="验证码"], '
    'input[title="验证码"]'
)
_SEL_SEND_CODE = (
    ".account-center-code-captcha, "
    'div.account-center-code-captcha:has-text("发送验证码"), '
    'div.account-center-code-captcha:has-text("获取验证码")'
)
_SEL_LOGIN_BTN = (
    "button.account-center-action-button, "
    ".account-center-submit button, "
    'button:has-text("登录")'
)
_SEL_PHONE_TAB = (
    ".account-center-switch-button.switch-switch.mobile, "
    "div.account-center-switch-button.mobile, "
    'div.account-center-switch-button:has-text("手机登录"), '
    '.account-center-switch-row >> text=手机登录, '
    '[role="tab"]:has-text("手机登录"), '
    '[role="tab"]:has-text("验证码登录"), '
    'button:has-text("手机号登录"), '
    'text=手机登录'
)
_SEL_QR_HINT = (
    'div.daren-login-container--header:has-text("扫码登录"), '
    ".daren-login-container--header, "
    "text=扫码登录"
)
# 影刀「切换密码登录」：扫码态右上角切换图标，class 常为 login-switcher--*
_SEL_SWITCHER = (
    "[class*='login-switcher'], "
    ".login-switcher, "
    "[class*='LoginSwitcher']"
)
_SEL_AGREE = (
    "input.auxo-checkbox-input, "
    'label.auxo-checkbox-wrapper input[type="checkbox"], '
    '.index_checkGroup__APFcZ input[type="checkbox"]'
)
# 真滑块容器；字节系登录弹层 class/id 常变，需配文案兜底（见 _maybe_wait_slider）
_SEL_SLIDER = (
    "#ecomLoginForm-slide-container, "
    "#captcha_container, "
    "#captcha-verify, "
    "#vc_captcha_box, "
    ".vc-captcha-verify, "
    "[class*='captcha_verify'], "
    "[class*='captcha-verify'], "
    "[class*='CaptchaVerify'], "
    "[id*='captcha_container'], "
    "iframe[src*='captcha'], "
    "iframe[src*='verify']"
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
    """登录表单壳或输入框是否可见（含扫码壳，不要求已切到手机号）。"""
    for sel in (_SEL_MOBILE_INPUT, _SEL_CODE_INPUT, _SEL_LOGIN_SHELL):
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=timeout_ms):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def login_controls_ready(page: Any, *, timeout_ms: int = 400) -> bool:
    """是否出现**可操作**的登录控件（手机框 / Tab / 扫码切换）。

    知识点：仅凭 URL 含 ``/login`` 不够——退登或首屏时常先出 loading /
    扫码骨架，``input[name=mobile]`` 尚未挂上。过早填号会报
    「未找到手机号输入框」并在外层误标 ``phone_login_done`` 卡死。
    """
    for sel in (_SEL_MOBILE_INPUT, _SEL_PHONE_TAB, _SEL_SWITCHER, _SEL_QR_HINT):
        if _visible(page, sel, timeout_ms=timeout_ms):
            return True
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


def _click_text(page: Any, text: str, *, timeout_ms: int = 2500) -> bool:
    """按可见文案点击（影刀语义选择器的 Playwright 等价）。"""
    try:
        loc = page.get_by_text(str(text), exact=True)
        if loc.count() <= 0:
            loc = page.get_by_text(str(text), exact=False)
        if loc.count() <= 0:
            return False
        loc.first.click(timeout=timeout_ms)
        return True
    except Exception:  # noqa: BLE001
        return False


def _fill_first(page: Any, selector: str, text: str, *, timeout_ms: int = 8000) -> bool:
    try:
        loc = page.locator(selector).first
        loc.click(timeout=timeout_ms)
        try:
            loc.fill(str(text), timeout=timeout_ms)
            if loc.input_value(timeout=timeout_ms) == str(text):
                return True
        except Exception:  # noqa: BLE001
            pass
        # 部分表单依赖键盘事件更新状态。只在已定位的输入框内清空并逐字输入。
        loc.press("ControlOrMeta+a", timeout=timeout_ms)
        loc.press_sequentially(str(text), timeout=timeout_ms)
        return loc.input_value(timeout=timeout_ms) == str(text)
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
        _click_text(page, "登录即代表同意", timeout_ms=2000)
    except Exception:  # noqa: BLE001
        return


def _describe_login_ui(page: Any) -> str:
    """诊断当前登录 UI 态，写入日志便于对照影刀分支。"""
    flags = []
    if _visible(page, _SEL_MOBILE_INPUT, timeout_ms=200):
        flags.append("mobile_input")
    if _visible(page, _SEL_PHONE_TAB, timeout_ms=200):
        flags.append("phone_tab")
    if _visible(page, _SEL_QR_HINT, timeout_ms=200):
        flags.append("qr")
    if _visible(page, _SEL_SWITCHER, timeout_ms=200):
        flags.append("switcher")
    if _visible(page, _SEL_LOGIN_SHELL, timeout_ms=200):
        flags.append("shell")
    return ",".join(flags) or "none"


def _switch_to_phone_tab(page: Any, *, rounds: int = 8) -> None:
    """对齐 process34：扫码 → 点 switcher；邮箱态 → 点「手机登录」。

    默认多轮：退登后首屏常先转圈（``auxo-spin``），控件晚几百毫秒才挂上。
    """
    log = get_logger("doudian.browser.phone_login")
    for i in range(max(1, rounds)):
        if _visible(page, _SEL_MOBILE_INPUT, timeout_ms=700):
            log.info("步骤:已露出手机号输入框 round=%s ui=%s", i + 1, _describe_login_ui(page))
            return

        # 1) 扫码态：点右上角切换到账密/验证码表单（影刀「切换密码登录」）
        switched = False
        if _visible(page, _SEL_QR_HINT, timeout_ms=400) or _visible(
            page, _SEL_SWITCHER, timeout_ms=400
        ):
            switched = _click_first(page, _SEL_SWITCHER, timeout_ms=2500)
            if not switched:
                # 个别构建把切换画成图标按钮，无稳定 class，再试邻近文案
                switched = _click_text(page, "密码登录", timeout_ms=1500)
            if switched:
                log.info("步骤:扫码态已点切换 round=%s", i + 1)
                time.sleep(1.0)

        # 2) 邮箱/账密态：点「手机登录」Tab
        clicked_tab = _click_first(page, _SEL_PHONE_TAB, timeout_ms=2000)
        if not clicked_tab:
            clicked_tab = _click_text(page, "手机登录", timeout_ms=1500)
        if clicked_tab:
            log.info("步骤:已点手机登录 Tab round=%s", i + 1)
            time.sleep(0.8)
            if _visible(page, _SEL_MOBILE_INPUT, timeout_ms=1500):
                return
            continue

        # 3) 「商家」入口（部分聚合登录页）
        if _click_text(page, "商家", timeout_ms=800):
            time.sleep(0.8)
            continue

        log.info(
            "步骤:等待手机登录控件 round=%s ui=%s",
            i + 1,
            _describe_login_ui(page),
        )
        time.sleep(0.6)


def _maybe_wait_slider(page: Any) -> None:
    """发送验证码后若出现**真滑块**→云码过码（失败再人工）。

    知识点
    ------
    - 短信「发送验证码」按钮 class 含 captcha，不能当滑块
    - 抖店登录滑块弹层常晚于点击 0.5~3s 才挂上，且 DOM 不总是
      ``#captcha_container``；只靠窄选择器会**整段跳过云码**直接去接码
      （短信其实发不出去，表现为接码超时）
    - 因此短轮询：窄选择器 + ``page_shows_captcha``（含 iframe / 文案
      「请完成下列验证」「拖动完成上方拼图」）

    随后才会走 ``wait_login_sms_code``（默认 MySQL，可选蜂鸟；对照影刀 process37）。
    """
    log = get_logger("doudian.browser.phone_login")
    from ..publish.human_gate import ensure_page_no_captcha, page_shows_captcha

    hit_via = ""
    deadline = time.time() + 6.0
    while time.time() < deadline:
        if _visible(page, _SEL_SLIDER, timeout_ms=350):
            hit_via = "selector:slider"
            break
        showing, via = page_shows_captcha(page)
        if showing:
            hit_via = via or "page_shows_captcha"
            break
        time.sleep(0.35)
    if not hit_via:
        log.info("步骤:发送验证码后未检测到滑块，继续接码")
        return
    log.info("步骤:检测到滑块验证码 via=%s，开始过码", hit_via)
    ensure_page_no_captcha(page, stage="登录发送验证码")


def ensure_phone_sms_login(
    page: Any,
    *,
    phone: str | None = None,
    shop: str | None = None,
    cookies: list[dict[str, Any]] | None = None,
    sms_provider: str | None = None,
) -> dict[str, Any]:
    """在当前页执行一次手机号短信登录，并可在进主页前完成选店。

    ``shop`` 有值时：点「登录」后若出现账户列表弹窗，立刻走 process36
    （``select_account_shop``），再返回给外层轮询等主页 Cookie。

    ``sms_provider``：``mysql``（默认）或 ``fnyunhao``；见 ``resolve_sms_provider``。

    :return: 摘要（attempted / sent_code / code_filled / account_shop 等）
    :raises BrowserLoginError: 缺手机号、填表失败、接码失败等
    """
    log = get_logger("doudian.browser.phone_login")
    provider = resolve_sms_provider(sms_provider)
    summary: dict[str, Any] = {
        "attempted": False,
        "skipped": False,
        "phone_masked": "",
        "sent_code": False,
        "code_filled": False,
        "clicked_login": False,
        "account_shop": None,
        "sms_provider": provider,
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

    # 登录页可能还在跳转 / loading：必须等到可操作控件，不能只看 URL。
    # 退登后 URL 很快变成 /login/common，但扫码壳与手机框常晚 1~3s 才出现。
    deadline = time.time() + 30
    while time.time() < deadline:
        if login_controls_ready(page, timeout_ms=350):
            break
        if login_form_visible(page, timeout_ms=350):
            # 壳在但控件未齐：再给一小段时间，避免空壳上硬切 Tab
            time.sleep(0.5)
            if login_controls_ready(page, timeout_ms=350):
                break
        time.sleep(0.5)
    else:
        log.warning(
            "步骤:等待登录控件超时 ui=%s url=%s",
            _describe_login_ui(page),
            page.url,
        )

    _switch_to_phone_tab(page)
    if not _visible(page, _SEL_MOBILE_INPUT, timeout_ms=5000):
        ui = _describe_login_ui(page)
        raise BrowserLoginError(
            "未找到手机号输入框。请确认当前页是抖店登录（手机登录 Tab）。"
            f" ui={ui} url={page.url!r}"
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
    # 点击瞬间：蜂鸟筛 time>=sent_at；mysql 作 since/not_before，避免旧码
    sent_at = datetime.now()
    summary["sent_code"] = True
    summary["sent_at"] = sent_at.strftime("%Y-%m-%d %H:%M:%S")
    log.info(
        "步骤:已点发送验证码，等待滑块/短信 provider=%s sent_at=%s",
        provider,
        summary["sent_at"],
    )
    time.sleep(2.0)
    _maybe_wait_slider(page)
    # 影刀在点发送后还会再等一段时间再查库
    time.sleep(3.0)

    try:
        code = wait_login_sms_code(
            mobile,
            provider=provider,
            sent_at=sent_at,
        )
    except SmsCodeError as exc:
        raise BrowserLoginError(f"接码失败: {exc}") from exc
    if not code:
        if provider == "fnyunhao":
            raise BrowserLoginError(
                "未获取到短信验证码（蜂鸟云号）。请确认 FNYUNHAO_TOKEN / ensure_token，"
                "以及点击发送之后该手机号已有新短信。"
            )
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
