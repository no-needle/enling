# -*- coding: utf-8 -*-
"""抖店短信 provider：再导出 + mysql/fnyunhao 分支（不打外网）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from doudian.browser import sms_code as doudian_sms
from common import sms as common_sms


def test_doudian_reexports_common_sms():
    assert doudian_sms.wait_sms_code is common_sms.wait_sms_code
    assert doudian_sms.extract_sms_code is common_sms.extract_sms_code
    assert doudian_sms.SmsCodeError is common_sms.SmsCodeError


def test_resolve_sms_provider_default_mysql(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DOUDIAN_SMS_PROVIDER", raising=False)
    assert doudian_sms.resolve_sms_provider() == "mysql"
    assert doudian_sms.resolve_sms_provider(None) == "mysql"
    assert doudian_sms.resolve_sms_provider("") == "mysql"


def test_resolve_sms_provider_env_and_arg(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_SMS_PROVIDER", "fnyunhao")
    assert doudian_sms.resolve_sms_provider() == "fnyunhao"
    # 显式参数优先于 env
    assert doudian_sms.resolve_sms_provider("mysql") == "mysql"
    assert doudian_sms.resolve_sms_provider("FNYUNHAO") == "fnyunhao"


def test_resolve_sms_provider_unknown_falls_back(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DOUDIAN_SMS_PROVIDER", raising=False)
    assert doudian_sms.resolve_sms_provider("redis") == "mysql"


def test_pick_earliest_sms_after_skips_before_and_picks_earliest():
    sent_at = datetime(2026, 12, 4, 10, 0, 0)
    rows = [
        {
            "smsId": 1,
            "time": "2026-12-04 09:59:50",
            "content": "【抖音商城】验证码：1111，15分钟内输入有效",
        },
        {
            "smsId": 3,
            "time": "2026-12-04 10:00:20",
            "content": "【抖音商城】验证码：3333，15分钟内输入有效",
        },
        {
            "smsId": 2,
            "time": "2026-12-04 10:00:05",
            "content": "【抖音商城】验证码：2222，15分钟内输入有效",
        },
    ]
    picked = doudian_sms.pick_earliest_sms_after(rows, sent_at)
    assert picked is not None
    assert picked["smsId"] == 2
    assert doudian_sms.extract_sms_code(str(picked["content"])) == "2222"


def test_pick_earliest_sms_after_empty_when_all_before():
    sent_at = datetime(2026, 12, 4, 12, 0, 0)
    rows = [{"smsId": 1, "time": "2026-12-04 11:00:00", "content": "验证码：1234"}]
    assert doudian_sms.pick_earliest_sms_after(rows, sent_at) is None


def test_wait_login_sms_code_mysql_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DOUDIAN_SMS_PROVIDER", raising=False)
    called: dict[str, Any] = {}

    def fake_mysql(phone, *, attempts=None, interval_sec=None, **kwargs):
        called["phone"] = phone
        called["kwargs"] = kwargs
        return "654321"

    code = doudian_sms.wait_login_sms_code(
        "19179655345",
        provider="mysql",
        mysql_wait=fake_mysql,
    )
    assert code == "654321"
    assert called["phone"] == "19179655345"
    # 未传 sent_at：不强制 since/not_before
    assert "since" not in called["kwargs"]
    assert "not_before" not in called["kwargs"]


def test_wait_login_sms_code_mysql_passes_sent_at_window():
    """点击发送后：宽查 since=sent_at-1min，not_before=sent_at 丢掉旧码。"""
    sent_at = datetime(2026, 12, 4, 14, 0, 0)
    called: dict[str, Any] = {}

    def fake_mysql(phone, *, attempts=None, interval_sec=None, **kwargs):
        called["phone"] = phone
        called.update(kwargs)
        return "112233"

    code = doudian_sms.wait_login_sms_code(
        "19179655345",
        provider="mysql",
        sent_at=sent_at,
        mysql_wait=fake_mysql,
    )
    assert code == "112233"
    assert called["phone"] == "19179655345"
    assert called["not_before"] == sent_at
    assert called["since"] == datetime(2026, 12, 4, 13, 59, 0)


def test_wait_login_sms_code_fnyunhao_path():
    sent_at = datetime(2026, 12, 4, 10, 0, 0)
    ensure_calls: list[int] = []

    def fake_ensure():
        ensure_calls.append(1)
        return "tok"

    def fake_fn_wait(phone, *, attempts=None, interval_sec=None, fetch_row=None):
        assert phone == "13800138000"
        row = fetch_row()
        assert row is not None
        return doudian_sms.extract_sms_code(str(row["content"]))

    def fake_fetch():
        return {
            "smsId": 9,
            "time": "2026-12-04 10:00:01",
            "content": "【抖音商城】验证码：8888，15分钟内输入有效",
        }

    code = doudian_sms.wait_login_sms_code(
        "13800138000",
        provider="fnyunhao",
        sent_at=sent_at,
        ensure_token_fn=fake_ensure,
        fnyunhao_wait=fake_fn_wait,
        fnyunhao_fetch_row=fake_fetch,
    )
    assert code == "8888"
    assert ensure_calls == [1]


def test_wait_login_sms_code_fnyunhao_requires_sent_at():
    with pytest.raises(doudian_sms.SmsCodeError, match="sent_at"):
        doudian_sms.wait_login_sms_code(
            "13800138000",
            provider="fnyunhao",
            ensure_token_fn=lambda: "tok",
            fnyunhao_wait=lambda *a, **k: "1",
        )


def test_fetch_fnyunhao_row_after_uses_client_page():
    sent_at = datetime(2026, 12, 4, 10, 0, 0)
    client = MagicMock()
    client.fetch_sms_page.return_value = {
        "code": 200,
        "data": {
            "rows": [
                {
                    "smsId": 1,
                    "time": "2026-12-04 09:00:00",
                    "content": "旧码：1111",
                },
                {
                    "smsId": 2,
                    "time": "2026-12-04 10:00:30",
                    "content": "【抖音商城】验证码：9999，15分钟内输入有效",
                },
            ]
        },
    }
    row = doudian_sms.fetch_fnyunhao_row_after("13800138000", sent_at, client=client)
    assert row is not None
    assert row["smsId"] == 2
    client.fetch_sms_page.assert_called_once_with("13800138000")
