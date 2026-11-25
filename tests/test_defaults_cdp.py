"""全局 CDP 默认值。"""

from __future__ import annotations

import pytest

from common.defaults import DEFAULT_CDP_URL, resolve_cdp_url


def test_resolve_cdp_explicit():
    assert resolve_cdp_url("http://a:1", "http://b:2") == "http://a:1"


def test_resolve_cdp_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CHROME_CDP", "http://env:9222")
    assert resolve_cdp_url(None, "") == "http://env:9222"


def test_resolve_cdp_default(monkeypatch: pytest.MonkeyPatch):
    for k in (
        "CHROME_CDP",
        "DOUDIAN_CHROME_CDP",
        "BIANJIE_CHROME_CDP",
        "BROWSER_CDP",
    ):
        monkeypatch.delenv(k, raising=False)
    assert resolve_cdp_url(None) == DEFAULT_CDP_URL
