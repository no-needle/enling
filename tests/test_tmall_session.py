# -*- coding: utf-8 -*-
"""天猫 Session 导入 / 落盘：纯函数单测（不连外网）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tmall.client import TmallClient
from tmall.session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    filter_tmall_cookies,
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
    got = parse_cookie_header("Cookie: cookie2=c2; _tb_token_=tb; unb=123")
    names = {c["name"]: c["value"] for c in got}
    assert names["cookie2"] == "c2"
    assert names["_tb_token_"] == "tb"


def test_import_cookie_header(tmp_path: Path):
    path, payload = import_cookie_header(
        "cookie2=abc123; _tb_token_=tok",
        session_path=tmp_path / "s.json",
    )
    assert path.is_file()
    assert payload["token"] == "abc123"
    assert payload["domain"] == "sell.publish.tmall.com"


def test_import_accepts_tb_token_without_cookie2(tmp_path: Path):
    path, payload = import_cookie_header(
        "_tb_token_=only-token; unb=99",
        session_path=tmp_path / "s2.json",
    )
    assert path.is_file()
    assert payload["token"] in {"only-token", "99"}


def test_normalize_cookie_input_json_object():
    raw = {
        "url": "https://myseller.taobao.com/",
        "cookies": [
            {
                "name": "cookie2",
                "value": "sid-json",
                "domain": ".taobao.com",
                "path": "/",
                "httpOnly": True,
            }
        ],
    }
    got = normalize_cookie_input(raw)
    assert len(got) == 1
    assert got[0]["name"] == "cookie2"


def test_import_cookies_any_from_json_file(tmp_path: Path):
    src = tmp_path / "tmall_cookies.json"
    src.write_text(
        json.dumps(
            {
                "cookies": [
                    {
                        "name": "cookie2",
                        "value": "from-file",
                        "domain": ".taobao.com",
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


def test_import_cookies_any_requires_login_cookie():
    with pytest.raises(SessionImportError):
        import_cookies_any(
            [{"name": "tracknick", "value": "x", "domain": ".taobao.com"}]
        )


def test_filter_tmall_cookies_keeps_taobao_and_tmall():
    raw = [
        {
            "name": "cookie2",
            "value": "s1",
            "domain": ".taobao.com",
            "path": "/",
        },
        {
            "name": "_tb_token_",
            "value": "t1",
            "domain": ".tmall.com",
            "path": "/",
        },
        {"name": "other", "value": "x", "domain": ".google.com", "path": "/"},
    ]
    got = filter_tmall_cookies(raw)
    names = {c["name"] for c in got}
    assert "cookie2" in names
    assert "_tb_token_" in names
    assert "other" not in names


def test_cookies_to_session_payload_and_write(tmp_path: Path):
    payload = cookies_to_session_payload(
        [
            {
                "name": "cookie2",
                "value": "v",
                "domain": ".taobao.com",
                "path": "/",
            }
        ]
    )
    path = write_session_payload(payload, tmp_path / "sess.json")
    client = TmallClient()
    client.load_session(path)
    assert client.token == "v"
    assert client.domain == "sell.publish.tmall.com"


def test_looks_like_login_page():
    assert TmallClient.looks_like_login_page(
        "<html>请登录</html>", "https://login.taobao.com/"
    )
    assert not TmallClient.looks_like_login_page(
        "<html>发布商品</html>", "https://sell.publish.tmall.com/"
    )


def test_cli_help():
    from tmall.cli import build_parser

    parser = build_parser()
    assert parser.parse_args(["session", "whoami"]).session_command == "whoami"
