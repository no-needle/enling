"""设备库：按电脑+浏览器存取 deviceId。"""

from pathlib import Path

import pytest

from bianjie.device.store import (
    lookup_device_id,
    normalize_browser,
    resolve_device_id,
    upsert_device,
)


def test_normalize_browser_keeps_chrome_distinct():
    assert normalize_browser("Chrome") == "chrome"
    assert normalize_browser("google-chrome") == "chrome"
    assert normalize_browser("msedge") == "msedge"
    assert normalize_browser("firefox") == "firefox"
    assert normalize_browser("chromium") == "chromium"
    with pytest.raises(ValueError):
        normalize_browser("safari-old")


def test_upsert_lookup_and_resolve(tmp_path: Path):
    store = tmp_path / "devices.json"
    device_id = "AAAABBBBCCCCDDDDEEEEFFFF00001111,22223333444455556666777788889999"

    upsert_device(
        device_id=device_id,
        machine="PC-A",
        browser="chrome",
        path=store,
    )
    assert lookup_device_id(machine="PC-A", browser="chrome", path=store) == device_id
    # chrome 与 chromium 分开存，互不覆盖
    assert lookup_device_id(machine="PC-A", browser="chromium", path=store) is None

    assert (
        resolve_device_id(
            explicit="EXPLICIT,VALUE",
            machine="PC-A",
            browser="chrome",
            path=store,
        )
        == "EXPLICIT,VALUE"
    )
    assert (
        resolve_device_id(
            explicit="",
            machine="PC-A",
            browser="chrome",
            path=store,
        )
        == device_id
    )
    with pytest.raises(LookupError):
        resolve_device_id(explicit="", machine="PC-B", browser="chrome", path=store)


def test_ensure_device_id_auto_collects_when_missing(tmp_path: Path, monkeypatch):
    """库中无记录时，ensure_device_id 应自动采集并落库。"""
    from bianjie.device import collect as device_collect

    store = tmp_path / "devices.json"
    fake = "AUTO1111222233334444555566667777,AUTO88889999AAAABBBBCCCCDDDDEEEE"

    def _fake_collect(browser: str = "chrome", *, headless: bool = True) -> str:
        assert browser == "chrome"
        return fake

    monkeypatch.setattr(device_collect, "collect_device_id", _fake_collect)
    got = device_collect.ensure_device_id(
        explicit="",
        machine="PC-NEW",
        browser="chrome",
        path=store,
        headless=True,
    )
    assert got == fake
    assert lookup_device_id(machine="PC-NEW", browser="chrome", path=store) == fake
    # 第二次应直接命中库，不再依赖采集
    assert (
        device_collect.ensure_device_id(
            machine="PC-NEW",
            browser="chrome",
            path=store,
        )
        == fake
    )
