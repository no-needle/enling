# -*- coding: utf-8 -*-
"""登录成功判定须稳定，避免 iframe 闪断误关页。"""

from __future__ import annotations

from time import monotonic

import pytest

from tmall.browser.phone_login import BrowserLoginError, _wait_until_qianniu_home


class _FakePage:
    def __init__(self) -> None:
        self.url = "https://myseller.taobao.com/home.htm/QnworkbenchHome/"
        self.goto_calls = 0

    def wait_for_timeout(self, _ms: int) -> None:
        return None

    def goto(self, url: str, **_kwargs) -> None:
        self.goto_calls += 1
        self.url = url


def test_wait_until_home_rejects_flicker(monkeypatch):
    page = _FakePage()
    # 交替 True/False：streak 无法攒满 → 超时失败，不能当登录成功。
    flip = {"v": False}

    def fake_home(_page):
        flip["v"] = not flip["v"]
        return flip["v"]

    monkeypatch.setattr("tmall.browser.phone_login.on_qianniu_homepage", fake_home)
    with pytest.raises(BrowserLoginError, match="未进入千牛工作台"):
        _wait_until_qianniu_home(
            page, monotonic() + 0.6, stable_ms=800, settle_ms=0
        )
    assert page.goto_calls == 0


def test_wait_until_home_stable_then_refresh(monkeypatch):
    page = _FakePage()
    monkeypatch.setattr(
        "tmall.browser.phone_login.on_qianniu_homepage", lambda _p: True
    )
    monkeypatch.setattr(
        "tmall.browser.phone_login.login_form_visible", lambda _p: False
    )
    _wait_until_qianniu_home(
        page, monotonic() + 5, stable_ms=600, settle_ms=0
    )
    assert page.goto_calls == 1
