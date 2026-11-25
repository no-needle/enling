"""抖店真实浏览器登录：启发式与无 CDP 路径（不连外网）。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from doudian.browser.login import (
    BrowserLoginError,
    cookies_indicate_logged_in,
    ensure_browser_login,
    prepare_publish_browser,
    resolve_cdp_url,
    sync_session_from_cdp_once,
    url_looks_like_login,
)


def test_cookies_indicate_logged_in_requires_sessionid():
    assert not cookies_indicate_logged_in([])
    assert not cookies_indicate_logged_in(
        [{"name": "ttwid", "value": "x", "domain": ".jinritemai.com"}]
    )
    assert not cookies_indicate_logged_in(
        [{"name": "sessionid", "value": "  ", "domain": ".jinritemai.com"}]
    )
    assert cookies_indicate_logged_in(
        [{"name": "sessionid", "value": "sid1", "domain": ".jinritemai.com"}]
    )


def test_url_looks_like_login():
    assert url_looks_like_login("https://fxg.jinritemai.com/login/common")
    assert url_looks_like_login(
        "https://fxg.jinritemai.com/ffa/mshop/homepage/index"
    ) is False
    assert url_looks_like_login(
        "https://sso.jinritemai.com/account/login?xxx"
    )
    assert url_looks_like_login("https://passport.jinritemai.com/")


def test_resolve_cdp_url_prefers_arg(monkeypatch: pytest.MonkeyPatch):
    from common.defaults import DEFAULT_CDP_URL

    monkeypatch.setenv("DOUDIAN_CHROME_CDP", "http://env:9222")
    monkeypatch.delenv("CHROME_CDP", raising=False)
    assert resolve_cdp_url("http://arg:9333") == "http://arg:9333"
    assert resolve_cdp_url(None) == "http://env:9222"
    monkeypatch.delenv("DOUDIAN_CHROME_CDP", raising=False)
    assert resolve_cdp_url(None) == DEFAULT_CDP_URL


def test_sync_once_writes_session_when_cookies_ok(tmp_path: Path):
    cookies = [
        {
            "name": "sessionid",
            "value": "browser-sid",
            "domain": ".jinritemai.com",
            "path": "/",
        },
        {
            "name": "ttwid",
            "value": "tt",
            "domain": ".jinritemai.com",
            "path": "/",
        },
    ]
    path = tmp_path / "out.json"
    with patch(
        "doudian.browser.login.fetch_cookies_via_cdp",
        return_value=cookies,
    ):
        summary = sync_session_from_cdp_once(
            cdp_url="http://127.0.0.1:9222",
            session_path=path,
        )
    assert summary["ok"] is True
    assert summary["mode"] == "sync-once"
    assert path.is_file()
    text = path.read_text(encoding="utf-8")
    assert "browser-sid" in text


def test_sync_once_rejects_missing_sessionid():
    with patch(
        "doudian.browser.login.fetch_cookies_via_cdp",
        return_value=[{"name": "ttwid", "value": "x", "domain": ".jinritemai.com"}],
    ):
        with pytest.raises(BrowserLoginError, match="sessionid"):
            sync_session_from_cdp_once(cdp_url="http://127.0.0.1:9222")


def test_cli_ensure_login_help():
    from doudian.cli import build_parser

    parser = build_parser()
    args = parser.parse_args(
        ["session", "ensure-login", "--cdp", "http://127.0.0.1:9222", "--timeout", "10"]
    )
    assert args.session_command == "ensure-login"
    assert args.timeout == 10.0
    args2 = parser.parse_args(["session", "keepalive", "--skip-fx-token"])
    assert args2.session_command == "keepalive"
    assert args2.skip_fx_token is True
    args3 = parser.parse_args(["session", "sync-once"])
    assert args3.session_command == "sync-once"


def test_prepare_publish_browser_chains_launch_and_login():
    with (
        patch(
            "common.browser.ensure_chrome_cdp",
            return_value={"ok": True, "launched": True, "cdp_url": "http://127.0.0.1:9222"},
        ),
        patch(
            "doudian.browser.login.ensure_browser_login",
            return_value={
                "ok": True,
                "mode": "ensure-login",
                "final_url": "https://fxg.jinritemai.com/",
            },
        ) as login,
    ):
        out = prepare_publish_browser(cdp_url="http://127.0.0.1:9222", timeout_sec=12)
    assert out["ok"] is True
    assert out["chrome"]["launched"] is True
    assert out["login"]["mode"] == "ensure-login"
    login.assert_called_once()
    assert login.call_args.kwargs["timeout_sec"] == 12.0
