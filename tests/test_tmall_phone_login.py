"""模拟千牛表单导航，验证短信步骤和已登录短路。"""

import pytest  # pytest 用于检查登录失败分支。

from tmall.browser import BrowserLoginError, ensure_login
from tmall.browser.phone_login import CODE, FRAME, LOGIN_URL, PHONE


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.first = self

    def is_visible(self):
        return self.selector == FRAME and self.page.url.endswith("/login")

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

    def goto(self, url, **kwargs):
        assert url == LOGIN_URL
        self.url = "https://login.taobao.com/login"

    def frame_locator(self, selector):
        assert selector == FRAME
        return self

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_text(self, name, *, exact):
        return self.locator(name)

    def get_by_role(self, role, *, name, exact):
        return self.locator(name)


def test_existing_session_does_not_send_sms():
    page = FakePage(LOGIN_URL)
    assert ensure_login(page, phone="", wait_sms_code=lambda **_: pytest.fail("不应查短信"))[
        "already_logged_in"
    ]


def test_logs_in_with_sms(monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("about:blank")

    def wait_sms(*, phone, not_before):
        assert phone == "13900000001"
        assert not_before
        assert page.actions[-1] == "获取验证码"
        return "123456"

    assert ensure_login(page, phone="13900000001", wait_sms_code=wait_sms) == {
        "ok": True, "already_logged_in": False,
    }
    assert page.actions == [
        "短信登录", (PHONE, "13900000001"), "获取验证码", (CODE, "123456"), "登录",
    ]


@pytest.mark.parametrize(("phone", "message"), [("", "缺少天猫登录手机号"), ("13900000001", "未收到")])
def test_login_errors(phone, message, monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    page = FakePage("about:blank")
    with pytest.raises(BrowserLoginError, match=message):
        ensure_login(page, phone=phone, wait_sms_code=lambda **_: "")
