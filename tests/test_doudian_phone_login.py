# -*- coding: utf-8 -*-
"""手机号登录开关与跳过逻辑（不连浏览器）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from doudian.browser import phone_login
from doudian.browser.phone_login import (
    login_controls_ready,
    phone_login_enabled,
    resolve_login_phone,
)


def test_resolve_login_phone_arg_over_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_LOGIN_PHONE", "19179655345")
    assert resolve_login_phone("13800138000") == "13800138000"
    assert resolve_login_phone(None) == "19179655345"


def test_phone_login_enabled_default_when_phone_set(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DOUDIAN_PHONE_LOGIN", raising=False)
    monkeypatch.setenv("DOUDIAN_LOGIN_PHONE", "19179655345")
    assert phone_login_enabled() is True


def test_phone_login_disabled_by_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_LOGIN_PHONE", "19179655345")
    monkeypatch.setenv("DOUDIAN_PHONE_LOGIN", "0")
    assert phone_login_enabled() is False


def test_phone_login_off_without_phone(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DOUDIAN_LOGIN_PHONE", raising=False)
    monkeypatch.delenv("DOUDIAN_PHONE_LOGIN", raising=False)
    assert phone_login_enabled() is False


def test_login_controls_ready_false_when_nothing_visible(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(phone_login, "_visible", lambda *_a, **_k: False)
    assert login_controls_ready(MagicMock()) is False


def test_login_controls_ready_true_on_switcher(monkeypatch: pytest.MonkeyPatch):
    def fake_visible(_page, selector, *, timeout_ms=0):
        return "login-switcher" in selector

    monkeypatch.setattr(phone_login, "_visible", fake_visible)
    assert login_controls_ready(MagicMock()) is True


def test_maybe_wait_slider_uses_page_shows_captcha(monkeypatch: pytest.MonkeyPatch):
    """窄选择器未命中时，仍应走 page_shows_captcha → ensure_page_no_captcha。"""
    calls: list[str] = []
    monkeypatch.setattr(phone_login, "_visible", lambda *_a, **_k: False)
    monkeypatch.setattr(
        "doudian.publish.human_gate.page_shows_captcha",
        lambda _p: (True, "text:请完成下列验证"),
    )
    monkeypatch.setattr(
        "doudian.publish.human_gate.ensure_page_no_captcha",
        lambda _p, stage="": calls.append(stage),
    )
    monkeypatch.setattr(phone_login.time, "sleep", lambda *_a, **_k: None)
    phone_login._maybe_wait_slider(MagicMock())
    assert calls == ["登录发送验证码"]


def test_maybe_wait_slider_skips_when_no_captcha(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(phone_login, "_visible", lambda *_a, **_k: False)
    monkeypatch.setattr(
        "doudian.publish.human_gate.page_shows_captcha",
        lambda _p: (False, ""),
    )

    def boom(*_a, **_k):
        raise AssertionError("不应过码")

    monkeypatch.setattr(
        "doudian.publish.human_gate.ensure_page_no_captcha", boom
    )
    monkeypatch.setattr(phone_login.time, "time", lambda: 0)
    # deadline = 0+6，再让 time 立刻超过
    times = {"n": 0}

    def fake_time():
        times["n"] += 1
        return 0.0 if times["n"] == 1 else 100.0

    monkeypatch.setattr(phone_login.time, "time", fake_time)
    monkeypatch.setattr(phone_login.time, "sleep", lambda *_a, **_k: None)
    phone_login._maybe_wait_slider(MagicMock())


def _stub_phone_login_page_ready(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """最小可走完填号→发送→接码的 page stub。"""
    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/login/common"
    monkeypatch.setattr(phone_login, "login_controls_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(phone_login, "login_form_visible", lambda *_a, **_k: True)
    monkeypatch.setattr(phone_login, "_switch_to_phone_tab", lambda *_a, **_k: None)
    monkeypatch.setattr(phone_login, "_visible", lambda *_a, **_k: True)
    monkeypatch.setattr(phone_login, "_check_agree", lambda *_a, **_k: None)
    monkeypatch.setattr(phone_login, "_fill_first", lambda *_a, **_k: True)
    monkeypatch.setattr(phone_login, "_click_first", lambda *_a, **_k: True)
    monkeypatch.setattr(phone_login, "_maybe_wait_slider", lambda *_a, **_k: None)
    monkeypatch.setattr(phone_login.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "doudian.browser.shop_switch.account_shop_modal_visible",
        lambda *_a, **_k: False,
    )
    return page


def test_ensure_phone_sms_login_default_mysql(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("DOUDIAN_LOGIN_PHONE", "19179655345")
    monkeypatch.delenv("DOUDIAN_SMS_PROVIDER", raising=False)
    page = _stub_phone_login_page_ready(monkeypatch)
    seen: dict[str, object] = {}

    def fake_wait(mobile, *, provider=None, sent_at=None, **_k):
        seen["mobile"] = mobile
        seen["provider"] = provider
        seen["sent_at"] = sent_at
        return "123456"

    monkeypatch.setattr(phone_login, "wait_login_sms_code", fake_wait)
    summary = phone_login.ensure_phone_sms_login(page)
    assert summary["sms_provider"] == "mysql"
    assert summary["code_filled"] is True
    assert seen["provider"] == "mysql"
    assert seen["sent_at"] is not None


def test_ensure_phone_sms_login_fnyunhao_provider(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("DOUDIAN_LOGIN_PHONE", "13800138000")
    page = _stub_phone_login_page_ready(monkeypatch)
    seen: dict[str, object] = {}

    def fake_wait(mobile, *, provider=None, sent_at=None, **_k):
        seen["provider"] = provider
        seen["sent_at"] = sent_at
        return "654321"

    monkeypatch.setattr(phone_login, "wait_login_sms_code", fake_wait)
    summary = phone_login.ensure_phone_sms_login(page, sms_provider="fnyunhao")
    assert summary["sms_provider"] == "fnyunhao"
    assert seen["provider"] == "fnyunhao"
    assert seen["sent_at"] is not None
    assert summary.get("sent_at")
