# -*- coding: utf-8 -*-
"""common.browser.launch：端口解析 / CDP 探测 / 日常 profile（不真开浏览器）。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from common.browser.launch import (
    ChromeLaunchError,
    chrome_profile_locked,
    ensure_automation_chrome_cdp,
    ensure_chrome_cdp,
    launch_chrome_with_cdp,
    parse_cdp_port,
    probe_cdp,
    resolve_user_data_dir,
)


def test_parse_cdp_port():
    assert parse_cdp_port("http://127.0.0.1:9222") == 9222
    assert parse_cdp_port("http://127.0.0.1:9333/") == 9333
    assert parse_cdp_port("bad", default=9222) == 9222


def test_probe_cdp_false_on_error():
    with patch(
        "common.browser.launch.urlopen",
        side_effect=OSError("down"),
    ):
        assert probe_cdp("http://127.0.0.1:9222") is False


def test_resolve_user_data_dir_prefers_daily(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    daily = tmp_path / "User Data"
    daily.mkdir()
    monkeypatch.delenv("CHROME_USER_DATA_DIR", raising=False)
    monkeypatch.delenv("DOUDIAN_CHROME_USER_DATA_DIR", raising=False)
    monkeypatch.delenv("DOUDIAN_CHROME_ISOLATED_PROFILE", raising=False)
    with patch(
        "common.browser.launch.default_chrome_user_data_dir",
        return_value=daily,
    ):
        assert resolve_user_data_dir() == daily


def test_chrome_profile_locked(tmp_path: Path):
    assert chrome_profile_locked(tmp_path) is False
    (tmp_path / "SingletonLock").write_text("x", encoding="utf-8")
    assert chrome_profile_locked(tmp_path) is True


def test_ensure_chrome_cdp_already_ready():
    with patch("common.browser.launch.probe_cdp", return_value=True):
        out = ensure_chrome_cdp("http://127.0.0.1:9222")
    assert out["ok"] is True
    assert out["launched"] is False


def test_ensure_chrome_cdp_auto_launch_daily_profile(tmp_path: Path):
    probes = [False, False, True]

    def _probe(_url: str, **_kw):
        return probes.pop(0) if probes else True

    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_bytes(b"x")
    profile = tmp_path / "User Data"

    with (
        patch("common.browser.launch.probe_cdp", side_effect=_probe),
        patch(
            "common.browser.launch.find_chrome_executable",
            return_value=fake_exe,
        ),
        patch("common.browser.launch.chrome_profile_locked", return_value=False),
        patch("common.browser.launch.subprocess.Popen") as popen,
    ):
        popen.return_value = MagicMock(pid=4242)
        out = ensure_chrome_cdp(
            "http://127.0.0.1:9222",
            user_data_dir=profile,
            wait_sec=5,
            poll_sec=0.01,
        )

    assert out["ok"] is True
    assert out["launched"] is True
    assert out["pid"] == 4242
    args = popen.call_args[0][0]
    assert any(a.startswith("--remote-debugging-port=9222") for a in args)
    assert any(str(profile.resolve()) in a for a in args)
    assert "--profile-directory=Default" in args


def test_launch_refuses_locked_profile_without_cdp(tmp_path: Path):
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_bytes(b"x")
    profile = tmp_path / "User Data"
    profile.mkdir()
    (profile / "SingletonLock").write_text("x", encoding="utf-8")

    with (
        patch(
            "common.browser.launch.find_chrome_executable",
            return_value=fake_exe,
        ),
        patch("common.browser.launch.probe_cdp", return_value=False),
    ):
        with pytest.raises(ChromeLaunchError, match="已在运行"):
            launch_chrome_with_cdp(
                cdp_url="http://127.0.0.1:9222",
                user_data_dir=profile,
            )


def test_launch_chrome_missing_exe():
    with patch(
        "common.browser.launch.find_chrome_executable",
        return_value=None,
    ):
        with pytest.raises(ChromeLaunchError, match="找不到"):
            launch_chrome_with_cdp(cdp_url="http://127.0.0.1:9222")


def test_ensure_automation_chrome_cdp_uses_automation_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    """运行期入口固定 automation profile，且 prefer_default_profile=False。"""
    auto = tmp_path / ".chrome_automation_profile"
    auto.mkdir()
    monkeypatch.setenv("CHROME_USER_DATA_DIR", str(auto))
    monkeypatch.delenv("CHROME_CDP", raising=False)
    called: dict = {}

    def _fake_ensure(url, **kwargs):
        called["url"] = url
        called["kwargs"] = kwargs
        return {
            "ok": True,
            "launched": False,
            "cdp_url": url.rstrip("/"),
            "ready": True,
            "user_data_dir": str(auto),
        }

    with patch("common.browser.launch.ensure_chrome_cdp", side_effect=_fake_ensure):
        out = ensure_automation_chrome_cdp("http://127.0.0.1:9222")

    assert out["ok"] is True
    assert called["url"] == "http://127.0.0.1:9222"
    assert called["kwargs"]["prefer_default_profile"] is False
    assert Path(called["kwargs"]["user_data_dir"]) == auto
