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


def test_fetch_latest_sms_row_uses_since(monkeypatch: pytest.MonkeyPatch):
    """since 绝对时间窗：created_at > since。"""
    from datetime import datetime

    from common.sms import fetch_latest_sms_row

    captured: dict = {}

    class FakeDb:
        def query(self, *, table, where, params):
            captured["table"] = table
            captured["where"] = where
            captured["params"] = params
            return [
                {
                    "id": 3,
                    "content": "验证码 112233",
                    "created_at": "2026-12-04 13:50:00",
                }
            ]

    row = fetch_latest_sms_row(
        "19179655345",
        since=datetime(2026, 12, 4, 13, 49, 0),
        client=FakeDb(),
    )
    assert row and row["id"] == 3
    assert captured["where"] == "phone = %s AND created_at > %s"
    assert captured["params"] == ("19179655345", "2026-12-04 13:49:00")


def test_fetch_latest_sms_row_not_before_skips_old():
    """宽查窗内的旧短信被 not_before 丢掉，只留通过后的。"""
    from datetime import datetime

    from common.sms import fetch_latest_sms_row

    class FakeDb:
        def query(self, *, table, where, params):
            return [
                {
                    "id": 1,
                    "content": "旧码 111111",
                    "created_at": "2026-12-04 14:07:33",
                },
                {
                    "id": 2,
                    "content": "新码 222222",
                    "created_at": "2026-12-04 14:08:01",
                },
            ]

    row = fetch_latest_sms_row(
        "19179655345",
        since=datetime(2026, 12, 4, 14, 6, 53),
        not_before=datetime(2026, 12, 4, 14, 7, 53),
        client=FakeDb(),
    )
    assert row and row["id"] == 2
    assert "222222" in str(row.get("content"))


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
