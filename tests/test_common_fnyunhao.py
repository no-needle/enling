# -*- coding: utf-8 -*-
"""蜂鸟云号 common.fnyunhao：配置 / 取最新一条 / 轮询（responses mock，不打外网）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from common.fnyunhao import (
    FnyunhaoClient,
    FnyunhaoConfigError,
    FnyunhaoError,
    extract_sms_code,
    fetch_latest_sms,
    load_fnyunhao_config,
    mask_token,
    wait_sms_code,
)


def _ok_body(rows: list[dict], *, total: int | None = None) -> dict:
    return {
        "data": {"total": total if total is not None else len(rows), "rows": rows},
        "msg": "查询成功",
        "code": 200,
    }


def test_mask_token():
    assert mask_token("") == ""
    assert mask_token("short") == "***"
    assert mask_token("eyJhbGciOiJIUzI1NiJ9.payload.sig") == "eyJh….sig"


def test_load_config(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FNYUNHAO_TOKEN", "jwt-abc")
    monkeypatch.setenv("FNYUNHAO_TIMEOUT_SEC", "15")
    monkeypatch.setenv("FNYUNHAO_POLL_ATTEMPTS", "3")
    cfg = load_fnyunhao_config()
    assert cfg["token"] == "jwt-abc"
    assert cfg["timeout_sec"] == 15.0
    assert cfg["poll_attempts"] == 3
    assert cfg["base_url"] == "https://fnyunhao.com"


def test_require_token_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("FNYUNHAO_TOKEN", raising=False)
    monkeypatch.setattr(
        "common.fnyunhao.token_store.read_token_file", lambda path=None: ""
    )
    with pytest.raises(FnyunhaoConfigError, match="FNYUNHAO_TOKEN"):
        FnyunhaoClient(token="").fetch_latest_sms("13087797974")


def test_extract_reexport():
    assert (
        extract_sms_code("【抖音商城】验证码：2348，15分钟内输入有效") == "2348"
    )


@responses.activate
def test_fetch_latest_sms_takes_newest_by_sms_id(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FNYUNHAO_TOKEN", "test-jwt-token")
    monkeypatch.setenv("FNYUNHAO_LOOKBACK_SECONDS", "0")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json=_ok_body(
            [
                {
                    "smsId": 100,
                    "mobile": "13087797974",
                    "content": "验证码：1111",
                    "time": now,
                },
                {
                    "smsId": 1913336,
                    "mobile": "13087797974",
                    "content": "【抖音商城】验证码：2348，15分钟内输入有效",
                    "time": now,
                    "sendSmsPlatform": "抖音",
                },
            ]
        ),
        status=200,
    )
    row = fetch_latest_sms("13087797974")
    assert row is not None
    assert row["smsId"] == 1913336
    assert extract_sms_code(row["content"]) == "2348"

    req = responses.calls[0].request
    assert req.headers.get("token") == "test-jwt-token"
    qs = parse_qs(urlparse(req.url).query)
    assert qs["mobile"] == ["13087797974"]
    assert qs["pageNo"] == ["1"]
    assert qs["pageSize"] == ["10"]
    assert qs["pageNum"] == ["1"]


@responses.activate
def test_fetch_latest_drops_stale(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FNYUNHAO_TOKEN", "test-jwt-token")
    monkeypatch.setenv("FNYUNHAO_LOOKBACK_SECONDS", "60")
    stale = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json=_ok_body(
            [
                {
                    "smsId": 1,
                    "mobile": "13087797974",
                    "content": "验证码：9999",
                    "time": stale,
                }
            ]
        ),
        status=200,
    )
    assert fetch_latest_sms("13087797974") is None


@responses.activate
def test_api_error_code(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FNYUNHAO_TOKEN", "test-jwt-token")
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json={"code": 401, "msg": "未登录", "data": None},
        status=200,
    )
    with pytest.raises(FnyunhaoError, match="code=401"):
        fetch_latest_sms("13087797974")


@responses.activate
def test_token_invalid_code_hints_expiry(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FNYUNHAO_TOKEN", "bad-token")
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json={"code": 50004, "msg": "-", "data": None},
        status=200,
    )
    with pytest.raises(FnyunhaoError, match="FNYUNHAO_TOKEN"):
        fetch_latest_sms("13087797974")


@responses.activate
def test_wait_sms_code_polls_until_found(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FNYUNHAO_TOKEN", "test-jwt-token")
    monkeypatch.setenv("FNYUNHAO_LOOKBACK_SECONDS", "0")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json=_ok_body([]),
        status=200,
    )
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json=_ok_body(
            [
                {
                    "smsId": 2,
                    "mobile": "13087797974",
                    "content": "您的验证码是 556677",
                    "time": now,
                }
            ]
        ),
        status=200,
    )
    code = wait_sms_code("13087797974", attempts=3, interval_sec=0.01)
    assert code == "556677"
    assert len(responses.calls) == 2


def test_wait_sms_code_empty_on_timeout():
    code = wait_sms_code(
        "13087797974",
        attempts=2,
        interval_sec=0.01,
        fetch_row=lambda: None,
        client=FnyunhaoClient(token="x"),
    )
    assert code == ""


def test_wait_requires_phone():
    with pytest.raises(FnyunhaoError, match="手机号"):
        wait_sms_code("", client=FnyunhaoClient(token="x"))


def test_token_store_roundtrip(tmp_path):
    from common.fnyunhao.token_store import read_token_file, write_token_file

    path = tmp_path / ".fnyunhao_token"
    write_token_file("eyJhbGciOi.test.sig", path=path)
    assert read_token_file(path) == "eyJhbGciOi.test.sig"


@responses.activate
def test_login_with_sms_code_persists(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from common.fnyunhao import login_with_sms_code
    from common.fnyunhao.token_store import read_token_file

    path = tmp_path / ".fnyunhao_token"
    monkeypatch.setattr(
        "common.fnyunhao.auth.write_token_file",
        lambda token, path=path: __import__(
            "common.fnyunhao.token_store", fromlist=["write_token_file"]
        ).write_token_file(token, path=path),
    )
    responses.add(
        responses.POST,
        "https://fnyunhao.com/kuka-pro/web/login",
        json={
            "code": 200,
            "msg": "操作成功",
            "data": {"token": "eyJnew.token.value"},
        },
        status=200,
    )
    tok = login_with_sms_code(
        mobile="19179655345", code="447355", persist=True
    )
    assert tok == "eyJnew.token.value"
    assert read_token_file(path) == "eyJnew.token.value"
    body = responses.calls[0].request.body
    assert b"19179655345" in body
    assert b"447355" in body


@responses.activate
def test_request_login_sms(monkeypatch: pytest.MonkeyPatch):
    from common.fnyunhao import request_login_sms

    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/common/getCode",
        json={"code": 200, "msg": "操作成功", "data": None},
        status=200,
    )
    body = request_login_sms(
        mobile="19179655345", ticket="tr03xx", randstr="@aQv"
    )
    assert body["code"] == 200
    qs = parse_qs(urlparse(responses.calls[0].request.url).query)
    assert qs["ticket"] == ["tr03xx"]
    assert qs["randstr"] == ["@aQv"]


@responses.activate
def test_probe_token_ok(monkeypatch: pytest.MonkeyPatch):
    from common.fnyunhao import probe_token

    monkeypatch.setenv("FNYUNHAO_TOKEN", "live-token")
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json=_ok_body([]),
        status=200,
    )
    assert probe_token("live-token") is True


@responses.activate
def test_ensure_token_reuses_valid(monkeypatch: pytest.MonkeyPatch):
    from common.fnyunhao import ensure_token

    monkeypatch.setenv("FNYUNHAO_TOKEN", "live-token")
    responses.add(
        responses.GET,
        "https://fnyunhao.com/kuka-pro/web/sms/page",
        json=_ok_body([]),
        status=200,
    )
    assert ensure_token(token="live-token") == "live-token"


def test_client_ignores_system_proxy_by_default():
    """默认 Session 不读 HTTP(S)_PROXY，避免 Clash 下 SSL EOF。"""
    client = FnyunhaoClient(token="x" * 20)
    assert client._session.trust_env is False


def test_ensure_token_network_error_skips_cdp(monkeypatch: pytest.MonkeyPatch):
    """SSL/网络类探活失败应直接报错，不误开 CDP 换票。"""
    from common.fnyunhao import ensure_token

    called: list[str] = []

    def _boom(*_a, **_k):
        called.append("cdp")
        return "new"

    monkeypatch.setattr("common.fnyunhao.auth.refresh_token_via_cdp", _boom)

    class _Bad:
        _cfg = {"token": "live-token"}

        def fetch_sms_page(self, *_a, **_k):
            raise FnyunhaoError(
                "蜂鸟云号 HTTP 请求失败: SSLError(SSLEOFError(8, 'EOF'))"
            )

    with pytest.raises(FnyunhaoError, match="跳过换票"):
        ensure_token(token="live-token", client=_Bad())  # type: ignore[arg-type]
    assert called == []


def test_capture_get_code_ensures_automation_cdp_first(monkeypatch: pytest.MonkeyPatch):
    """换票前必须 ensure_automation_chrome_cdp（同自动化 profile / CDP）。"""
    from common.browser import ChromeLaunchError
    from common.fnyunhao.auth import capture_get_code_via_cdp

    ensured: list[bool] = []

    def _ensure(url=None, **_k):
        ensured.append(True)
        raise ChromeLaunchError("test-stop-after-ensure")

    monkeypatch.setattr(
        "common.browser.ensure_automation_chrome_cdp",
        _ensure,
    )
    with pytest.raises(FnyunhaoError, match="无法准备自动化"):
        capture_get_code_via_cdp(mobile="19179655345", timeout_s=1)
    assert ensured == [True]
