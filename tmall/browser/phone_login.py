"""千牛短信登录。以工作台路径和登录表单是否消失判定结果。"""

# datetime 用于排除发码前的旧短信，time.monotonic 用于计算页面等待期限。
from datetime import datetime
from time import monotonic
from urllib.parse import urlsplit  # 分开校验域名和路径，避免把登录跳转参数误判为首页。

# Playwright 的超时异常用于转换为可读错误，并避免输出可能带账号的浏览器调用详情。
from playwright.sync_api import Error

# 复用 MySQL 接码入口，保留现有轮询配置。
from common.sms import wait_sms_code as poll_sms_code

LOGIN_URL = "https://myseller.taobao.com/home.htm/QnworkbenchHome/"
FRAME = "#alibaba-login-box"
PHONE = "input[name=fm-sms-login-id], input[placeholder*='手机']"
CODE = "input[name=fm-sms-login-checkcode], input[placeholder*='验证码']"


class BrowserLoginError(RuntimeError):
    """登录步骤无法完成。"""


def _form(page):
    # 影刀记录的表单位于登录 iframe，页面直接渲染表单时用主文档。
    if page.locator(FRAME).first.is_visible():
        return page.frame_locator(FRAME)
    return page


def login_form_visible(page):
    return page.locator(FRAME).first.is_visible() or page.locator(
        "input[name=fm-login-id], " + PHONE
    ).first.is_visible()


def on_qianniu_homepage(page):
    address = urlsplit(page.url)
    return (
        address.hostname == "myseller.taobao.com"
        and address.path.rstrip("/") == "/home.htm/QnworkbenchHome"
        and not login_form_visible(page)
    )


def _wait_for(page, condition, deadline, message):
    while not condition(page):
        if monotonic() >= deadline:
            raise BrowserLoginError(message)
        page.wait_for_timeout(200)


def ensure_phone_sms_login(page, *, phone, wait_sms_code=poll_sms_code, timeout_sec=120):
    """发码后按手机号查询本轮短信，提交并等待进入工作台。"""
    phone = (phone or "").strip()
    if not phone:
        raise BrowserLoginError("缺少天猫登录手机号")
    if on_qianniu_homepage(page):
        return {"ok": True, "already_logged_in": True}
    deadline = monotonic() + timeout_sec

    def remaining_ms():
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
        # 只接受点击发码后入库的验证码，避免重试时填写上一次的短信。
        try:
            code = wait_sms_code(phone=phone, not_before=sent_at)
        except Exception:
            raise BrowserLoginError("查询千牛登录短信失败，请检查 MySQL 接码配置") from None
        if not code:
            raise BrowserLoginError("未收到千牛登录短信")
        if monotonic() >= deadline:
            raise BrowserLoginError("等待千牛登录短信超时")
        form.locator(CODE).first.fill(code, timeout=remaining_ms())
        form.get_by_role("button", name="登录", exact=True).first.click(timeout=remaining_ms())
        _wait_for(page, on_qianniu_homepage, deadline, "登录后未进入千牛工作台")
    except Error:
        raise BrowserLoginError("千牛登录表单操作失败，请检查页面或人工验证提示") from None
    return {"ok": True, "already_logged_in": False}
