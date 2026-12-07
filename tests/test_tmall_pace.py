# -*- coding: utf-8 -*-
"""天猫防风控节奏：张间 / 传图后 / 上架后等待。"""

from __future__ import annotations

from tmall.anti_risk import (
    PaceConfig,
    load_pace_config,
    sleep_after_publish,
    sleep_after_uploads,
    sleep_between_uploads,
)


def test_load_pace_config_defaults():
    cfg = load_pace_config(None)
    assert cfg.enabled is True
    assert cfg.upload_interval_min_sec == 3.0
    assert cfg.post_upload_min_sec == 40.0
    assert cfg.post_publish_min_sec == 40.0


def test_sleep_between_uploads_skips_last(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("tmall.anti_risk.time.sleep", lambda s: slept.append(s))
    monkeypatch.setattr(
        "tmall.anti_risk.random.uniform", lambda a, b: 7.5
    )
    cfg = PaceConfig()
    assert sleep_between_uploads(cfg, index=0, total=2) == 7.5
    assert slept == [7.5]
    slept.clear()
    assert sleep_between_uploads(cfg, index=1, total=2) == 0.0
    assert slept == []


def test_sleep_after_uploads_skips_draft():
    cfg = PaceConfig(skip_long_wait_when_draft=True)
    assert sleep_after_uploads(cfg, is_formal=False) == 0.0


def test_sleep_after_publish_only_when_ok(monkeypatch):
    monkeypatch.setattr("tmall.anti_risk.time.sleep", lambda _s: None)
    monkeypatch.setattr("tmall.anti_risk.random.uniform", lambda a, b: 90.0)
    cfg = PaceConfig()
    assert sleep_after_publish(cfg, ok=False, is_formal=True) == 0.0
    assert sleep_after_publish(cfg, ok=True, is_formal=True) == 90.0
