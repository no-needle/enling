# -*- coding: utf-8 -*-
"""ensure_login：优先复用工作台；表单出现则凭证登录；force_login 已登录快失败。"""

from __future__ import annotations

import pytest

from tmall.browser import auth as auth_mod


class _Page:
    def __init__(self) -> None:
        self.url = "about:blank"
        self._ticks = 0
        self.goto_calls = 0

    def goto(self, url: str, **_kwargs) -> None:
        self.url = url
        self.goto_calls += 1

    def wait_for_timeout(self, _ms: int) -> None:
        self._ticks += 1


def test_ensure_login_reuses_stable_workbench(monkeypatch):
    """已登录：无表单 + 工作台稳定 → already_logged_in，不走账密。"""
    page = _Page()
    calls = {"password": 0}

    monkeypatch.setattr(auth_mod, "open_login_page", lambda p: p.goto(auth_mod.LOGIN_URL))
    monkeypatch.setattr(auth_mod, "login_form_visible", lambda _p: False)
    monkeypatch.setattr(auth_mod, "on_qianniu_homepage", lambda _p: True)
    monkeypatch.setattr(
        auth_mod,
        "ensure_password_login",
        lambda *a, **k: calls.__setitem__("password", calls["password"] + 1)
        or {"ok": True, "method": "password"},
    )
    # rpa_action(page.goto, ...) 在复用回刷时会调到真 goto；Page.goto 已计数。
    monkeypatch.setattr(
        auth_mod,
        "rpa_action",
        lambda fn, *a, **k: fn(*a, **{kk: vv for kk, vv in k.items() if kk != "timeout"}),
    )

    out = auth_mod.ensure_login(
        page,
        account_name="shop:op",
        password="x",
        timeout_sec=30,
    )
    assert out["already_logged_in"] is True
    assert calls["password"] == 0
    assert page.goto_calls >= 2  # 入口 + 回刷


def test_ensure_login_credentials_when_form_appears(monkeypatch):
    """表单出现：即使 URL 像工作台，也不得跳过，必须凭证登录。"""
    page = _Page()
    calls = {"password": 0, "form_checks": 0}

    monkeypatch.setattr(auth_mod, "open_login_page", lambda p: p.goto(auth_mod.LOGIN_URL))

    def fake_form(_p):
        calls["form_checks"] += 1
        # 首轮 settle 后即见表单 → 复用立即失败，再走密码
        return True

    monkeypatch.setattr(auth_mod, "login_form_visible", fake_form)
    monkeypatch.setattr(
        auth_mod,
        "on_qianniu_homepage",
        lambda _p: True,  # 危险短切条件：有表单时仍不得 already_logged_in
    )

    def fake_password(page, **kwargs):
        calls["password"] += 1
        return {"ok": True, "already_logged_in": False, "method": "password"}

    monkeypatch.setattr(auth_mod, "ensure_password_login", fake_password)

    out = auth_mod.ensure_login(
        page,
        account_name="shop:op",
        password="x",
        timeout_sec=30,
    )
    assert out["method"] == "password"
    assert calls["password"] == 1
    assert calls["form_checks"] >= 1


def test_force_login_fails_fast_when_already_on_workbench(monkeypatch):
    page = _Page()
    monkeypatch.setattr(auth_mod, "open_login_page", lambda p: p.goto(auth_mod.LOGIN_URL))
    monkeypatch.setattr(auth_mod, "login_form_visible", lambda _p: False)
    monkeypatch.setattr(
        auth_mod,
        "_wait_until_qianniu_home",
        lambda *a, **k: None,  # 已在工作台
    )
    with pytest.raises(auth_mod.BrowserLoginError, match="发布站探活失败应走"):
        auth_mod.ensure_login(
            page,
            account_name="shop:op",
            password="x",
            force_login=True,
            timeout_sec=30,
        )
