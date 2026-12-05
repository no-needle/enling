"""千牛密码登录：mock 切 Tab / 填表（不打真站）。"""

from types import SimpleNamespace

import pytest

from tmall.browser import auth
from tmall.browser import password_login as pwd
from tmall.browser.phone_login import BrowserLoginError


class _Loc:
    def __init__(self, visible=True):
        self._visible = visible
        self.fill_calls = []
        self.click_calls = 0

    def is_visible(self):
        return self._visible

    def fill(self, value, timeout=None):
        self.fill_calls.append(value)

    def click(self, timeout=None):
        self.click_calls += 1


class _Form:
    def __init__(self):
        self.account = _Loc()
        self.password = _Loc()
        self.tab = _Loc()
        self.login_btn = _Loc()
        self._mode = "sms"

    def locator(self, selector):
        first = SimpleNamespace(
            is_visible=lambda: False,
            fill=lambda *a, **k: None,
            click=lambda *a, **k: None,
        )
        # Tab 选择器优先（含 password-login-tab-item），勿与提交按钮 password-login 混淆。
        if "password-login-tab" in selector or selector.strip().startswith(
            "a.password-login"
        ):
            first = self.tab

            def click(timeout=None):
                self.tab.click_calls += 1
                self._mode = "password"

            first.click = click
        elif "fm-login-id" in selector:
            first = self.account
            first.is_visible = lambda: self._mode == "password"
        elif "fm-login-password" in selector or "type=password" in selector:
            first = self.password
        elif "fm-submit" in selector:
            first = self.login_btn
        return SimpleNamespace(first=first)

    def get_by_text(self, text, exact=True):
        return SimpleNamespace(first=_Loc(visible=False))

    def get_by_role(self, role, name=None, exact=True):
        return SimpleNamespace(first=self.login_btn)


class _Page:
    def __init__(self, url="https://myseller.taobao.com/home.htm/login"):
        self.url = url
        self.form = _Form()
        self._home = False

    def locator(self, selector):
        # iframe 可见，走 frame 路径由 _form 处理；测试直接 patch _form
        return SimpleNamespace(first=_Loc(visible=True))

    def frame_locator(self, selector):
        return self.form

    def wait_for_timeout(self, ms):
        pass

    def bring_to_front(self):
        pass


def test_password_login_fills_account_and_password(monkeypatch):
    page = _Page()
    monkeypatch.setattr(pwd, "_form", lambda p: page.form)
    monkeypatch.setattr(pwd, "login_form_visible", lambda p: True)
    monkeypatch.setattr(pwd, "on_qianniu_homepage", lambda p: page._home)

    def after_login(p, *, stage):
        page._home = True

    monkeypatch.setattr(pwd, "_maybe_handle_slider", after_login)

    # 初始非密码态，需点 Tab
    page.form._mode = "sms"
    out = pwd.ensure_password_login(
        page, account_name="qn_user", password="secret", timeout_sec=5
    )
    assert out["ok"] is True
    assert out["method"] == "password"
    assert out["already_logged_in"] is False
    assert page.form.account.fill_calls == ["qn_user"]
    assert page.form.password.fill_calls == ["secret"]
    assert page.form.login_btn.click_calls >= 1


def test_password_login_requires_account():
    with pytest.raises(BrowserLoginError, match="账号名"):
        pwd.ensure_password_login(
            _Page(), account_name="", password="x", timeout_sec=1
        )


def test_ensure_login_prefers_password(monkeypatch):
    page = object()
    calls = {}

    monkeypatch.setattr(auth, "on_qianniu_homepage", lambda p: False)
    monkeypatch.setattr(auth, "open_login_page", lambda p: None)
    monkeypatch.setattr(auth, "login_form_visible", lambda p: True)
    monkeypatch.setattr(
        auth,
        "_wait_for",
        lambda page, cond, deadline, msg: None,
    )

    def fake_pwd(p, *, account_name, password, timeout_sec):
        calls["password"] = (account_name, password)
        return {"ok": True, "already_logged_in": False, "method": "password"}

    def boom(*_a, **_k):
        raise AssertionError("不应走短信")

    monkeypatch.setattr(auth, "ensure_password_login", fake_pwd)
    monkeypatch.setattr(auth, "ensure_phone_sms_login", boom)
    out = auth.ensure_login(
        page, account_name="acc", password="pw", phone="13900000000"
    )
    assert out["method"] == "password"
    assert calls["password"] == ("acc", "pw")


def test_ensure_login_falls_back_to_sms(monkeypatch):
    page = object()

    monkeypatch.setattr(auth, "on_qianniu_homepage", lambda p: False)
    monkeypatch.setattr(auth, "open_login_page", lambda p: None)
    monkeypatch.setattr(auth, "login_form_visible", lambda p: True)
    monkeypatch.setattr(
        auth, "_wait_for", lambda page, cond, deadline, msg: None
    )

    def fake_sms(p, *, phone, timeout_sec, wait_sms_code):
        assert phone == "13900000000"
        return {"ok": True, "already_logged_in": False}

    monkeypatch.setattr(auth, "ensure_phone_sms_login", fake_sms)
    out = auth.ensure_login(page, phone="13900000000", password="")
    assert out["method"] == "sms"


def test_ensure_login_needs_credentials(monkeypatch):
    monkeypatch.setattr(auth, "on_qianniu_homepage", lambda p: False)
    monkeypatch.setattr(auth, "open_login_page", lambda p: None)
    monkeypatch.setattr(auth, "login_form_visible", lambda p: True)
    monkeypatch.setattr(
        auth, "_wait_for", lambda page, cond, deadline, msg: None
    )
    with pytest.raises(BrowserLoginError, match="密码|手机号"):
        auth.ensure_login(object(), phone=None, password=None)
