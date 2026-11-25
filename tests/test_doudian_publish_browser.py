# -*- coding: utf-8 -*-
"""DoudianPublishBrowser / risk.from_page 接线（不真开浏览器）。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from doudian.browser.login import BrowserLoginError
from doudian.browser.runtime import (
    DoudianPublishBrowser,
    build_persistent_launch_kwargs,
    stealth_enabled,
)
from doudian.publish.risk import DoudianBrowserRiskSession


def test_stealth_launch_kwargs_default(monkeypatch, tmp_path):
    monkeypatch.delenv("DOUDIAN_CHROME_STEALTH", raising=False)
    assert stealth_enabled() is True
    kw = build_persistent_launch_kwargs(
        user_data_dir=tmp_path / "p",
        chrome_exe=tmp_path / "chrome.exe",
    )
    ignore = kw.get("ignore_default_args") or []
    assert "--enable-automation" in ignore
    assert "--no-sandbox" in ignore
    assert kw.get("chromium_sandbox") is True
    # 不再传 AutomationControlled：Chrome 会黄条提示不受支持的命令行标记
    assert not any(
        "AutomationControlled" in a for a in (kw.get("args") or [])
    )
    assert kw["executable_path"].endswith("chrome.exe")


def test_stealth_can_disable(monkeypatch, tmp_path):
    monkeypatch.setenv("DOUDIAN_CHROME_STEALTH", "0")
    assert stealth_enabled() is False
    kw = build_persistent_launch_kwargs(
        user_data_dir=tmp_path / "p",
        stealth=False,
    )
    # 关闭 stealth 时仍去掉 --no-sandbox，避免顶栏黄条
    assert kw.get("ignore_default_args") == ["--no-sandbox"]
    assert kw.get("chromium_sandbox") is True
    assert not any(
        "AutomationControlled" in a for a in (kw.get("args") or [])
    )


def test_open_refuses_locked_automation_profile(tmp_path):
    profile = tmp_path / "auto_profile"
    profile.mkdir()
    (profile / "SingletonLock").write_text("x", encoding="utf-8")
    br = DoudianPublishBrowser(user_data_dir=profile, sync_from_daily=False)
    with pytest.raises(BrowserLoginError, match="占用"):
        br.open()


def test_wait_until_logged_in_success():
    br = DoudianPublishBrowser(user_data_dir=".")
    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/ffa/mshop/homepage/index"
    page.goto = MagicMock()
    ctx = MagicMock()
    ctx.cookies.return_value = [
        {"name": "sessionid", "value": "sid", "domain": ".jinritemai.com"}
    ]
    br._page = page
    br._context = ctx

    with patch.object(br, "sync_session", return_value={"cookies": [{}], "token": "t"}):
        out = br.wait_until_logged_in(timeout_sec=2, poll_sec=0.1)

    assert out["ok"] is True
    assert out["mode"] == "ensure_login"
    page.goto.assert_called()


def test_risk_from_page_does_not_own_browser():
    page = MagicMock()
    page.goto = MagicMock()
    page.context.cookies.return_value = []
    risk = DoudianBrowserRiskSession.from_page(page)
    assert risk._owns_browser is False
    with patch("doudian.publish.risk.NetworkListener"):
        with patch("doudian.publish.risk.ensure_page_no_captcha", create=True):
            # human_gate import inside _prepare_create_page
            with patch(
                "doudian.publish.human_gate.ensure_page_no_captcha"
            ):
                risk.connect(navigate=True)
    risk.close()
    # 外部 page 不应被置为「浏览器已关」以外的杀进程逻辑；引用可清空
    assert risk._page is None
