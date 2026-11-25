# -*- coding: utf-8 -*-
"""公共接码 common.sms：抽取与轮询（不连真实 MySQL）。"""

from __future__ import annotations

import pytest

from common.sms import SmsCodeError, extract_sms_code, wait_sms_code


def test_extract_prefers_4_to_8_digit_code():
    assert extract_sms_code("【抖店】验证码 384920，5分钟内有效") == "384920"
    assert extract_sms_code("code:1234") == "1234"


def test_extract_empty():
    assert extract_sms_code("") == ""
    assert extract_sms_code("没有数字") == ""


def test_wait_sms_code_returns_when_row_appears():
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        if calls["n"] < 2:
            return None
        return {"id": 9, "content": "您的验证码是 556677"}

    code = wait_sms_code(
        "19179655345",
        attempts=3,
        interval_sec=0.01,
        fetch_row=fetch,
    )
    assert code == "556677"
    assert calls["n"] == 2


def test_wait_sms_code_empty_on_timeout():
    code = wait_sms_code(
        "19179655345",
        attempts=2,
        interval_sec=0.01,
        fetch_row=lambda: None,
    )
    assert code == ""


def test_wait_sms_code_requires_phone():
    with pytest.raises(SmsCodeError):
        wait_sms_code("")


def test_fetch_requires_mysql_password(monkeypatch: pytest.MonkeyPatch):
    from common.sms import fetch_latest_sms_row

    monkeypatch.setenv("MYSQL_HOST", "h")
    monkeypatch.setenv("MYSQL_USER", "u")
    monkeypatch.setenv("MYSQL_DATABASE", "operation")
    monkeypatch.setenv("MYSQL_PASSWORD", "")
    with pytest.raises(SmsCodeError, match="MYSQL_PASSWORD"):
        fetch_latest_sms_row("19179655345")


def test_sms_env_fallback_to_doudian(monkeypatch: pytest.MonkeyPatch):
    """未设 SMS_* 时仍可读 DOUDIAN_SMS_POLL_ATTEMPTS。"""
    monkeypatch.delenv("SMS_POLL_ATTEMPTS", raising=False)
    monkeypatch.setenv("DOUDIAN_SMS_POLL_ATTEMPTS", "2")
    calls = {"n": 0}

    def fetch():
        calls["n"] += 1
        return None

    wait_sms_code("19179655345", interval_sec=0.01, fetch_row=fetch)
    assert calls["n"] == 2
