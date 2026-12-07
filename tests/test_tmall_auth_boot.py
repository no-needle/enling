# -*- coding: utf-8 -*-
"""ensure_login boot：未见表单前不得短切 already_logged_in。"""

from __future__ import annotations

import pytest

from tmall.browser import auth as auth_mod


class _Page:
    def __init__(self) -> None:
        self.url = "about:blank"
        self._ticks = 0

    def goto(self, url: str, **_kwargs) -> None:
        self.url = url

    def wait_for_timeout(self, _ms: int) -> None:
        self._ticks += 1


def test_ensure_login_waits_form_before_password(monkeypatch):
    page = _Page()
    calls = {"password": 0, "form_checks": 0}

    monkeypatch.setattr(auth_mod, "open_login_page", lambda p: p.goto(auth_mod.LOGIN_URL))

    def fake_form(_p):
        calls["form_checks"] += 1
        # 前几次模拟 iframe 未挂载，随后出现表单
        return calls["form_checks"] >= 3

    monkeypatch.setattr(auth_mod, "login_form_visible", fake_form)
    monkeypatch.setattr(
        auth_mod,
        "on_qianniu_homepage",
        lambda _p: True,  # 危险短切条件：若旧逻辑会直接 already_logged_in
    )

    def fake_password(page, **kwargs):
        calls["password"] += 1
        return {"ok": True, "already_logged_in": False, "method": "password"}

    monkeypatch.setattr(auth_mod, "ensure_password_login", fake_password)
    monkeypatch.setattr(
        auth_mod,
        "_wait_until_qianniu_home",
        lambda *a, **k: (_ for _ in ()).throw(auth_mod.BrowserLoginError("no")),
    )

    out = auth_mod.ensure_login(
        page,
        account_name="shop:op",
        password="x",
        timeout_sec=30,
    )
    assert out["method"] == "password"
    assert calls["password"] == 1
    assert calls["form_checks"] >= 3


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
