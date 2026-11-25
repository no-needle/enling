"""抖店 Session 导入 / 落盘：纯函数单测（不连外网）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from doudian.client import DoudianClient, TOKEN_COOKIE_NAME, make_request_lid
from doudian.session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    filter_doudian_cookies,
    format_cdp_setup_help,
    import_cookie_header,
    import_cookies_any,
    normalize_cookie_input,
    parse_cookie_header,
    write_session_payload,
)


def test_format_cdp_setup_help_points_to_cookie_import():
    text = format_cdp_setup_help()
    assert "import-cookie" in text


def test_parse_cookie_header():
    got = parse_cookie_header("Cookie: sessionid=sid; ttwid=tt; foo=bar")
    names = {c["name"]: c["value"] for c in got}
    assert names["sessionid"] == "sid"
    assert names["ttwid"] == "tt"


def test_import_cookie_header(tmp_path: Path):
    path, payload = import_cookie_header(
        "sessionid=abc123; ttwid=xyz",
        session_path=tmp_path / "s.json",
    )
    assert path.is_file()
    assert payload["token"] == "abc123"
    assert payload["domain"] == "fxg.jinritemai.com"


def test_normalize_cookie_input_json_object():
    raw = {
        "url": "https://fxg.jinritemai.com/",
        "cookies": [
            {
                "name": "sessionid",
                "value": "sid-json",
                "domain": ".jinritemai.com",
                "path": "/",
                "httpOnly": True,
            }
        ],
    }
    got = normalize_cookie_input(raw)
    assert len(got) == 1
    assert got[0]["name"] == "sessionid"


def test_import_cookies_any_from_json_file(tmp_path: Path):
    src = tmp_path / "doudian_cookies.json"
    src.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "sessionid",
                        "value": "from-file",
                        "domain": ".jinritemai.com",
                        "path": "/",
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    path, payload = import_cookies_any(src, session_path=tmp_path / "out.json")
    assert path.is_file()
    assert payload["token"] == "from-file"


def test_import_cookies_any_requires_sessionid():
    with pytest.raises(SessionImportError):
        import_cookies_any([{"name": "ttwid", "value": "x", "domain": ".jinritemai.com"}])


def test_filter_doudian_cookies_keeps_jinritemai_only():
    raw = [
        {
            "name": "sessionid",
            "value": "s1",
            "domain": ".jinritemai.com",
            "path": "/",
        },
        {"name": "other", "value": "x", "domain": ".google.com", "path": "/"},
        {
            "name": "ttwid",
            "value": "t1",
            "domain": "fxg.jinritemai.com",
            "path": "/",
        },
    ]
    got = filter_doudian_cookies(raw)
    names = {c["name"] for c in got}
    assert names == {"sessionid", "ttwid"}


def test_cookies_to_session_payload_sets_token():
    cookies = [
        {
            "name": "sessionid",
            "value": "tok-abc",
            "domain": ".jinritemai.com",
            "path": "/",
        },
        {
            "name": "ttwid",
            "value": "tt-1",
            "domain": ".jinritemai.com",
            "path": "/",
        },
    ]
    payload = cookies_to_session_payload(cookies)
    assert payload["token"] == "tok-abc"
    assert len(payload["cookies"]) == 2
    assert "jinritemai" in payload["api_base"]


def test_cookies_to_session_payload_requires_sessionid():
    with pytest.raises(SessionImportError):
        cookies_to_session_payload(
            [{"name": "ttwid", "value": "1", "domain": ".jinritemai.com", "path": "/"}]
        )


def test_write_and_load_session(tmp_path: Path):
    cookies = [
        {
            "name": TOKEN_COOKIE_NAME,
            "value": "sid-load",
            "domain": ".jinritemai.com",
            "path": "/",
        },
    ]
    payload = cookies_to_session_payload(cookies)
    path = tmp_path / "sess.json"
    write_session_payload(payload, path)
    assert json.loads(path.read_text(encoding="utf-8"))["token"] == "sid-load"

    client = DoudianClient()
    client.load_session(path)
    assert client.token == "sid-load"
    assert client.session.cookies.get(TOKEN_COOKIE_NAME) == "sid-load"


def test_make_request_lid_shape():
    lid = make_request_lid()
    assert lid.isdigit()
    assert 8 <= len(lid) <= 16


def test_build_common_params_includes_fp_and_bid():
    client = DoudianClient()
    client._fx_token = "tok-demo"
    client.session.cookies.set(
        "s_v_web_id", "verify_demo", domain=".jinritemai.com", path="/"
    )
    params = client.build_common_params()
    assert params["appid"] == "1"
    assert params["_bid"] == "ffa_goods"
    assert params["__token"] == "tok-demo"
    assert params["verifyFp"] == "verify_demo"
    assert params["fp"] == "verify_demo"
    assert "_lid" in params
    # 不伪造风控签名
    assert "a_bogus" not in params
    assert "msToken" not in params


def test_get_cookie_handles_name_conflict():
    """同名多域 Cookie 时 get_cookie / build_common_params 不炸。"""
    client = DoudianClient()
    client._fx_token = "tok"
    client.session.cookies.set(
        "s_v_web_id", "fp-a", domain=".jinritemai.com", path="/"
    )
    client.session.cookies.set(
        "s_v_web_id", "fp-b", domain="fxg.jinritemai.com", path="/"
    )
    got = client.get_cookie("s_v_web_id")
    assert got in {"fp-a", "fp-b"}
    params = client.build_common_params()
    assert params["verifyFp"] in {"fp-a", "fp-b"}
