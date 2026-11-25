# -*- coding: utf-8 -*-
"""日常 Chrome Default → 自动化目录同步（本地假目录）。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from common.browser.profile_sync import (
    ProfileSyncError,
    sync_daily_default_profile,
)


def test_sync_copies_default(tmp_path: Path):
    daily = tmp_path / "daily"
    default = daily / "Default"
    default.mkdir(parents=True)
    (default / "Cookies").write_bytes(b"cookie-db")
    (default / "Cache").mkdir()
    (default / "Cache" / "x").write_text("skip", encoding="utf-8")
    (daily / "Local State").write_text("{}", encoding="utf-8")

    dest = tmp_path / "auto"
    with (
        patch(
            "common.browser.profile_sync.default_chrome_user_data_dir",
            return_value=daily,
        ),
        patch(
            "common.browser.profile_sync.chrome_profile_locked",
            return_value=False,
        ),
    ):
        out = sync_daily_default_profile(dest, force=True)

    assert out["synced"] is True
    assert (dest / "Default" / "Cookies").read_bytes() == b"cookie-db"
    assert not (dest / "Default" / "Cache").exists()
    assert (dest / "Local State").is_file()


def test_sync_skips_when_exists(tmp_path: Path):
    daily = tmp_path / "daily"
    (daily / "Default").mkdir(parents=True)
    dest = tmp_path / "auto"
    (dest / "Default").mkdir(parents=True)
    with (
        patch(
            "common.browser.profile_sync.default_chrome_user_data_dir",
            return_value=daily,
        ),
        patch(
            "common.browser.profile_sync.chrome_profile_locked",
            return_value=False,
        ),
    ):
        out = sync_daily_default_profile(dest, force=False)
    assert out["synced"] is False


def test_sync_refuses_locked_daily(tmp_path: Path):
    daily = tmp_path / "daily"
    (daily / "Default").mkdir(parents=True)
    with (
        patch(
            "common.browser.profile_sync.default_chrome_user_data_dir",
            return_value=daily,
        ),
        patch(
            "common.browser.profile_sync.chrome_profile_locked",
            return_value=True,
        ),
    ):
        with pytest.raises(ProfileSyncError, match="正在运行"):
            sync_daily_default_profile(tmp_path / "auto", force=True)
