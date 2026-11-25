"""浏览器 Session 导入：纯函数单测（不连真实 Chrome）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bianjie.session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    filter_ecbis_cookies,
    format_cdp_setup_help,
    import_cookie_header,
    parse_cookie_header,
    write_session_payload,
)


def test_format_cdp_setup_help_points_to_cookie_import():
    text = format_cdp_setup_help()
    assert "import-cookie" in text
    assert "忽略" in text or "默认用户目录" in text


def test_parse_cookie_header():
    got = parse_cookie_header("Cookie: BI-token=tok; rsid=rid; foo=bar")
    names = {c["name"]: c["value"] for c in got}
    assert names["BI-token"] == "tok"
    assert names["rsid"] == "rid"


def test_import_cookie_header(tmp_path: Path):
    path, payload = import_cookie_header(
        "BI-token=abc; rsid=xyz",
        session_path=tmp_path / "s.json",
    )
    assert path.is_file()
    assert payload["token"] == "abc"


def test_filter_ecbis_cookies_keeps_ecbis_only():
    raw = [
        {"name": "BI-token", "value": "t1", "domain": ".ecbis.cn", "path": "/"},
        {"name": "other", "value": "x", "domain": ".google.com", "path": "/"},
        {"name": "rsid", "value": "r1", "domain": "waai.ecbis.cn", "path": "/"},
    ]
    got = filter_ecbis_cookies(raw)
    names = {c["name"] for c in got}
    assert names == {"BI-token", "rsid"}


def test_cookies_to_session_payload_sets_token():
    cookies = [
        {"name": "BI-token", "value": "tok-abc", "domain": ".ecbis.cn", "path": "/"},
        {"name": "rsid", "value": "rsid-1", "domain": ".ecbis.cn", "path": "/"},
    ]
    payload = cookies_to_session_payload(cookies)
    assert payload["token"] == "tok-abc"
    assert len(payload["cookies"]) == 2
    assert payload["domain"] == "waai.ecbis.cn"
    assert "biprodapi" in payload["api_base"]
    assert "biplugs" in payload["plugs_base"]


def test_cookies_to_session_payload_requires_auth_cookies():
    with pytest.raises(SessionImportError):
        cookies_to_session_payload(
            [{"name": "foo", "value": "1", "domain": ".ecbis.cn", "path": "/"}]
        )


def test_write_session_payload(tmp_path: Path):
    cookies = [
        {"name": "BI-token", "value": "tok", "domain": ".ecbis.cn", "path": "/"},
        {"name": "rsid", "value": "r", "domain": ".ecbis.cn", "path": "/"},
    ]
    payload = cookies_to_session_payload(cookies)
    path = tmp_path / "sess.json"
    write_session_payload(payload, path)
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["token"] == "tok"
    assert len(loaded["cookies"]) == 2
