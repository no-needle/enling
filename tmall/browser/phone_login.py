# -*- coding: utf-8 -*-
"""千牛短信登录。以工作台路径和登录表单是否消失判定结果。

对齐设计 ``2026-12-05-tmall-phone-login-design``：手机号 + MySQL 接码；
成功标准为进入千牛工作台（URL 含 ``QnworkbenchHome``），不做密码登录。
"""

# datetime：发码时刻，筛掉更早的旧短信。
from datetime import datetime

# time.monotonic：页面总超时用单调时钟，不受系统改时影响。
from time import monotonic

# urlsplit：分开校验域名和路径，避免把登录跳转参数误判为首页。
from urllib.parse import urlsplit

# typing：Playwright page / 可选注入。
from typing import Any, Callable

# Playwright 超时异常转为可读错误，避免把带账号的浏览器详情打出去。
from playwright.sync_api import Error

# common.sms：MySQL 接码；SmsCodeError 区分配置失败与空结果。
from common.sms import SmsCodeError
from common.sms import wait_sms_code as poll_sms_code

from common.runlog import get_logger

LOGIN_URL = "https://myseller.taobao.com/home.htm/QnworkbenchHome/"
FRAME = "#alibaba-login-box"
PHONE = "input[name=fm-sms-login-id], input[placeholder*='手机']"
CODE = "input[name=fm-sms-login-checkcode], input[placeholder*='验证码']"

# 阿里登录常见人机容器（发码后可能弹出）；文案兜底见 _captcha_hint_visible。
_CAPTCHA_SEL = (
    "#nocaptcha, "
    ".nc-container, "
    "#nc_1_wrapper, "
    "iframe[src*='captcha'], "
    "iframe[src*='punish'], "
    "[class*='baxia'], "
    "#baxia-dialog-content"
)


class BrowserLoginError(RuntimeError):
    """登录步骤无法完成。"""


def _form(page: Any) -> Any:
    # 影刀记录的表单位于登录 iframe；页面直接渲染表单时用主文档。
    if page.locator(FRAME).first.is_visible():
        return page.frame_locator(FRAME)
    return page


def login_form_visible(page: Any) -> bool:
    return page.locator(FRAME).first.is_visible() or page.locator(
        "input[name=fm-login-id], " + PHONE
    ).first.is_visible()


def on_qianniu_homepage(page: Any) -> bool:
    """是否已在千牛工作台首页。

    计划约定：URL **包含** ``QnworkbenchHome``（不要求 path 精确相等），
    且登录表单不可见，避免登录后落到带尾缀/index 的路径被误判失败。
    """
    address = urlsplit(page.url or "")
    host = (address.hostname or "").lower()
    path = address.path or ""
    if host != "myseller.taobao.com" and not host.endswith(".myseller.taobao.com"):
        return False
    if "QnworkbenchHome" not in path:
        return False
    return not login_form_visible(page)


def _wait_for(page: Any, condition: Callable[[Any], bool], deadline: float, message: str) -> None:
    while not condition(page):
        if monotonic() >= deadline:
            raise BrowserLoginError(message)
        page.wait_for_timeout(200)


def _captcha_hint_visible(page: Any) -> bool:
    """粗检人机验证是否出现（选择器 + 常见文案）。"""
    try:
        if page.locator(_CAPTCHA_SEL).first.is_visible():
            return True
    except Exception:  # noqa: BLE001
        pass
    for text in ("请完成验证", "拖动滑块", "安全验证", "点击按钮开始验证"):
        try:
            if page.get_by_text(text, exact=False).first.is_visible():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _maybe_handle_slider(page: Any) -> None:
    """发码后短等滑块；尽力走抖店 human_gate 云码，失败则明确报错。

    不把滑块逻辑再写一套：能复用 ``doudian.publish.human_gate`` 则复用；
    未装/失败时抛可读 ``BrowserLoginError``，避免接码空转难排查。
    """
    log = get_logger("tmall.browser.phone_login")
    deadline = monotonic() + 6.0
    hit = False
    while monotonic() < deadline:
        if _captcha_hint_visible(page):
            hit = True
            break
        page.wait_for_timeout(350)
    if not hit:
        log.info("步骤:发送验证码后未检测到滑块，继续接码")
        return
    log.info("步骤:检测到人机验证，尝试自动过码")
    try:
        from doudian.publish.human_gate import ensure_page_no_captcha

        ensure_page_no_captcha(page, stage="千牛登录发送验证码")
    except BrowserLoginError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise BrowserLoginError(
            "千牛登录出现人机验证，自动处理失败，请人工完成后再重试"
        ) from exc


def _poll_sms_within_deadline(
    *,
    phone: str,
    not_before: datetime,
    deadline: float,
    wait_sms_code: Callable[..., str],
) -> str:
    """在页面总超时内查码：按剩余时间压缩轮询次数，有码不丢弃。"""
    left = deadline - monotonic()
    if left <= 0:
        raise BrowserLoginError("等待千牛登录短信超时")
    interval = 6.0
    # 至少试 1 次；次数按剩余秒数 / 间隔封顶，避免默认 10×6s 撑破页面 deadline。
    attempts = max(1, min(10, int(left // interval) + (1 if left % interval > 0.5 else 0)))
    attempts = max(1, attempts)
    sleep_sec = min(interval, max(0.5, left / attempts))
    try:
        code = wait_sms_code(
            phone=phone,
            not_before=not_before,
            attempts=attempts,
            interval_sec=sleep_sec,
        )
    except SmsCodeError as exc:
        raise BrowserLoginError(f"查询千牛登录短信失败：{exc}") from None
    except Exception:
        raise BrowserLoginError("查询千牛登录短信失败，请检查 MySQL 接码配置") from None
    code = (code or "").strip()
    if code:
        # 有效码优先使用，即使轮询略微越过 deadline 也不丢弃。
        return code
    if monotonic() >= deadline:
        raise BrowserLoginError("等待千牛登录短信超时")
    raise BrowserLoginError("未收到千牛登录短信")


def ensure_phone_sms_login(
    page: Any,
    *,
    phone: str,
    wait_sms_code: Callable[..., str] = poll_sms_code,
    timeout_sec: float = 120,
) -> dict[str, Any]:
    """发码后按手机号查询本轮短信，提交并等待进入工作台。"""
    phone = (phone or "").strip()
    if not phone:
        raise BrowserLoginError("缺少天猫登录手机号")
    if on_qianniu_homepage(page):
        return {"ok": True, "already_logged_in": True}
    deadline = monotonic() + float(timeout_sec)

    def remaining_ms() -> int:
        return max(1, int((deadline - monotonic()) * 1000))

    try:
        _wait_for(page, login_form_visible, deadline, "千牛登录表单加载超时")
        form = _form(page)
        phone_input = form.locator(PHONE).first
        if not phone_input.is_visible():
            form.get_by_text("短信登录", exact=True).first.click(timeout=remaining_ms())
        phone_input.fill(phone, timeout=remaining_ms())
        sent_at = datetime.now().replace(microsecond=0)
        form.get_by_text("获取验证码", exact=True).first.click(timeout=remaining_ms())
        _maybe_handle_slider(page)
        code = _poll_sms_within_deadline(
            phone=phone, not_before=sent_at, deadline=deadline, wait_sms_code=wait_sms_code,
        )
        form.locator(CODE).first.fill(code, timeout=remaining_ms())
        form.get_by_role("button", name="登录", exact=True).first.click(timeout=remaining_ms())
        _wait_for(page, on_qianniu_homepage, deadline, "登录后未进入千牛工作台")
    except BrowserLoginError:
        raise
    except Error:
        raise BrowserLoginError("千牛登录表单操作失败，请检查页面或人工验证提示") from None
    return {"ok": True, "already_logged_in": False}
