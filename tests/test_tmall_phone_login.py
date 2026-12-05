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


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.first = self

    def is_visible(self):
        # 滑块选择器默认不可见，避免单测走入 human_gate。
        if any(k in self.selector for k in ("nocaptcha", "captcha", "baxia", "punish")):
            return False
        on_login = self.page.url.endswith("/login")
        if self.selector == FRAME:
            return on_login
        # 登录页表单控件可见；进首页后视为消失。
        return on_login

    def click(self, *, timeout):
        self.page.actions.append(self.selector)
        if self.selector == "登录":
            self.page.url = LOGIN_URL

    def fill(self, text, *, timeout):
        self.page.actions.append((self.selector, text))


class FakePage:
    def __init__(self, url):
        self.url = url
        self.actions = []
        self.waited = 0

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

    def wait_sms(*, phone, not_before, attempts=None, interval_sec=None):
        assert phone == "13900000001"
        assert not_before
        assert page.actions[-1] == "获取验证码"
        return "123456"

    assert ensure_login(page, phone="13900000001", wait_sms_code=wait_sms) == {
        "ok": True, "already_logged_in": False,
    }
    # Fake 上登录页手机框已可见，不必再点「短信登录」。
    assert page.actions == [
        (PHONE, "13900000001"), "获取验证码", (CODE, "123456"), "登录",
    ]


def test_empty_sms_is_not_timeout(monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("https://login.taobao.com/login")
    with pytest.raises(BrowserLoginError, match="未收到"):
        ensure_phone_sms_login(
            page, phone="13900000001", wait_sms_code=lambda **_: "", timeout_sec=30,
        )


def test_keeps_code_even_if_deadline_passed(monkeypatch):
    """轮询拿到有效码后即使略过 deadline 也不丢弃。"""
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("https://login.taobao.com/login")
    state = {"t": 0.0}
    monkeypatch.setattr(pl, "monotonic", lambda: state["t"])

    def wait_and_expire(**kwargs):
        state["t"] = 10.0  # 超过 timeout_sec=5 的 deadline
        return "654321"

    assert ensure_phone_sms_login(
        page, phone="13900000001", wait_sms_code=wait_and_expire, timeout_sec=5,
    )["ok"] is True
    assert (CODE, "654321") in page.actions


@pytest.mark.parametrize(("phone", "message"), [("", "缺少天猫登录手机号"), ("13900000001", "未收到")])
def test_login_errors(phone, message, monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("about:blank")
    with pytest.raises(BrowserLoginError, match=message):
        ensure_login(page, phone=phone, wait_sms_code=lambda **_: "")
