# -*- coding: utf-8 -*-
"""手机号登录开关与跳过逻辑（不连浏览器）。"""

from __future__ import annotations

import pytest

from doudian.browser.phone_login import phone_login_enabled, resolve_login_phone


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
