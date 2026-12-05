"""模拟千牛表单导航，验证短信步骤、首页判定与超时语义。"""

import pytest  # pytest 用于检查登录失败分支。

from tmall.browser import BrowserLoginError, ensure_login
from tmall.browser import phone_login as pl
from tmall.browser.phone_login import (
    CODE,
    FRAME,
    LOGIN_URL,
    PHONE,
    ensure_phone_sms_login,
    on_qianniu_homepage,
)


@pytest.fixture(autouse=True)
def _fast_slider_wait(monkeypatch):
    """人机门默认空等 6s；单测无滑块时设 0，避免空转拖慢。"""
    monkeypatch.setenv("TMALL_SLIDER_WAIT_SEC", "0")


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.first = self

    def is_visible(self):
        # 可操作人机相关选择器默认不可见，避免单测误进云码门。
        captcha_keys = (
            "nocaptcha", "captcha", "baxia", "punish", "tcaptcha",
            "nc_1_n1z", "btn_slide", "slider-btn", "slide-btn",
            "请完成验证", "拖动滑块", "安全验证", "点击按钮开始验证",
            "请按住滑块", "向右拖动", "拖动完成上方拼图",
        )
        if any(k in self.selector for k in captcha_keys):
            return False
        on_login = "/login" in (self.page.url or "")
        if self.selector == FRAME:
            return on_login
        # 模拟密码态：短信手机框先不可见，点「短信登录」后才露出。
        if getattr(self.page, "require_sms_tab", False) and not self.page.sms_tab_on:
            if "fm-sms-login-id" in self.selector or self.selector == "获取验证码":
                return False
            if self.selector in ("短信登录",) or "sms-login" in self.selector:
                return on_login
        # 登录页表单控件可见；进首页后视为消失。
        return on_login

    def click(self, *, timeout):
        self.page.actions.append(self.selector)
        sel = self.selector
        # 短信 Tab（含 class sms-login-tab-item）
        if sel == "短信登录" or "sms-login-tab" in sel:
            self.page.sms_tab_on = True
            return
        # 提交登录：文案「登录」或 fm-submit / button.sms-login
        if sel == "登录" or "fm-submit" in sel or (
            "sms-login" in sel and "tab" not in sel
        ):
            self.page.url = LOGIN_URL

    def fill(self, text, *, timeout):
        self.page.actions.append((self.selector, text))


class FakePage:
    def __init__(self, url, *, require_sms_tab=False):
        self.url = url
        self.actions = []
        self.waited = 0
        self.require_sms_tab = require_sms_tab
        self.sms_tab_on = not require_sms_tab

    def goto(self, url, **kwargs):
        assert url == LOGIN_URL
        self.url = "https://login.taobao.com/login"

    def frame_locator(self, selector):
        assert selector == FRAME
        return self

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_text(self, name, *, exact=False):
        return self.locator(name)

    def get_by_role(self, role, *, name, exact=False):
        return self.locator(name)

    def wait_for_timeout(self, ms):
        self.waited += int(ms)

    def bring_to_front(self):
        return None


def test_existing_session_does_not_send_sms():
    page = FakePage(LOGIN_URL)
    assert ensure_login(page, phone="", wait_sms_code=lambda **_: pytest.fail("不应查短信"))[
        "already_logged_in"
    ]


def test_homepage_accepts_path_variants():
    # 计划：URL 含 QnworkbenchHome 即可，不要求 path 精确相等。
    page = FakePage("https://myseller.taobao.com/home.htm/QnworkbenchHome/index")
    assert on_qianniu_homepage(page) is True


def test_logs_in_with_sms(monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("about:blank")

    def wait_sms(mobile, *, not_before=None, since=None, **_kwargs):
        assert mobile == "13900000001"
        assert not_before is not None and since is not None
        assert page.actions[-1] == "获取验证码"
        return "123456"

    assert ensure_login(page, phone="13900000001", wait_sms_code=wait_sms) == {
        "ok": True, "already_logged_in": False, "method": "sms",
    }
    # Fake 上登录页手机框已可见，不必再点「短信登录」。
    assert page.actions[0] == (PHONE, "13900000001")
    assert "获取验证码" in page.actions
    assert (CODE, "123456") in page.actions
    assert any(
        a == "登录" or (isinstance(a, str) and "fm-submit" in a)
        for a in page.actions
    )


def test_switches_to_sms_tab_before_fill(monkeypatch):
    """密码态先点短信登录，再填手机号。"""
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("https://login.taobao.com/login", require_sms_tab=True)

    assert ensure_phone_sms_login(
        page, phone="19179655345", wait_sms_code=lambda *_a, **_k: "888888", timeout_sec=30,
    )["ok"] is True
    assert (PHONE, "19179655345") in page.actions
    phone_at = page.actions.index((PHONE, "19179655345"))
    # 填号前必须先点过短信 Tab（class 或文案）。
    assert any(
        (isinstance(a, str) and ("短信登录" in a or "sms-login" in a))
        for a in page.actions[:phone_at]
    )


def test_sms_poll_mysql_window_floors_second_and_skew(monkeypatch):
    """since=整秒−1min；not_before=整秒−5s（避微秒竞态 + 时钟容差）。"""
    from datetime import datetime, timedelta

    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("https://login.taobao.com/login")
    seen: dict = {}

    def wait_sms(mobile, **kwargs):
        seen["phone"] = mobile
        seen.update(kwargs)
        return "438511"

    assert ensure_phone_sms_login(
        page, phone="19179655345", wait_sms_code=wait_sms, timeout_sec=30,
    )["ok"] is True
    assert seen["phone"] == "19179655345"
    assert seen["not_before"].microsecond == 0
    assert seen["since"].microsecond == 0
    assert seen["since"] == seen["not_before"] - timedelta(seconds=55)

    # 同秒微秒竞态：带 .847 的 not_before 会滤掉秒级 created_at。
    created = datetime(2026, 12, 5, 11, 28, 58)
    since, not_before = pl._mysql_sms_window(created.replace(microsecond=847000))
    assert not_before <= created
    assert since == created.replace(microsecond=0) - timedelta(minutes=1)


def test_empty_sms_is_not_timeout(monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("https://login.taobao.com/login")
    with pytest.raises(BrowserLoginError, match="未收到"):
        ensure_phone_sms_login(
            page, phone="13900000001", wait_sms_code=lambda *_a, **_k: "", timeout_sec=30,
        )


@pytest.mark.parametrize(
    ("phone", "message"),
    [("", "缺少天猫登录密码或手机号"), ("13900000001", "未收到")],
)
def test_login_errors(phone, message, monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("about:blank")
    with pytest.raises(BrowserLoginError, match=message):
        ensure_login(page, phone=phone, wait_sms_code=lambda *_a, **_k: "")
