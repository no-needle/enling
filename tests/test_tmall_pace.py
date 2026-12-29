# -*- coding: utf-8 -*-
"""天猫防风控节奏：张间 / 传图后 / 上架后等待。"""

from __future__ import annotations

from tmall.anti_risk import (
    PaceConfig,
    load_pace_config,
    sleep_after_publish,
    sleep_after_uploads,
    sleep_before_uploads,
    sleep_between_uploads,
)


def test_load_pace_config_defaults():
    cfg = load_pace_config(None)
    assert cfg.enabled is True
    assert cfg.upload_interval_min_sec == 3.0
    assert cfg.post_upload_min_sec == 40.0
    assert cfg.post_publish_min_sec == 40.0
    assert cfg.before_upload_min_sec == 5.0
    assert cfg.upload_batch_size == 5
    assert cfg.upload_batch_rest_min_sec == 15.0
    assert cfg.risk_cooldown_sec == 1800.0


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


def test_before_upload_wait_and_disable(monkeypatch):
    calls = []
    monkeypatch.setattr("tmall.anti_risk.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        "tmall.anti_risk.random.uniform",
        lambda a, b: calls.append((a, b)) or (a + b) / 2,
    )
    assert sleep_before_uploads(PaceConfig()) == 7.5
    assert calls[-1] == (5.0, 10.0)
    assert sleep_before_uploads(PaceConfig(enabled=False)) == 0.0


def test_batch_rest_replaces_normal_interval_at_batch_boundary(monkeypatch):
    calls = []
    monkeypatch.setattr("tmall.anti_risk.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        "tmall.anti_risk.random.uniform",
        lambda a, b: calls.append((a, b)) or (a + b) / 2,
    )
    cfg = PaceConfig()
    assert sleep_between_uploads(cfg, index=3, total=10) == 4.5
    assert calls[-1] == (3.0, 6.0)
    assert sleep_between_uploads(cfg, index=4, total=10) == 22.5
    assert calls[-1] == (15.0, 30.0)
    assert sleep_between_uploads(cfg, index=5, total=10) == 4.5
    assert calls[-1] == (3.0, 6.0)


def test_batch_rest_can_be_disabled(monkeypatch):
    calls = []
    monkeypatch.setattr("tmall.anti_risk.time.sleep", lambda _s: None)
    monkeypatch.setattr(
        "tmall.anti_risk.random.uniform",
        lambda a, b: calls.append((a, b)) or (a + b) / 2,
    )
    assert sleep_between_uploads(PaceConfig(upload_batch_size=0), index=4, total=10) == 4.5
    assert calls[-1] == (3.0, 6.0)


def test_pace_config_reads_upload_guard_overrides(monkeypatch):
    monkeypatch.setenv("TMALL_BEFORE_UPLOAD_WAIT_MIN_SEC", "1")
    monkeypatch.setenv("TMALL_BEFORE_UPLOAD_WAIT_MAX_SEC", "2")
    monkeypatch.setenv("TMALL_UPLOAD_BATCH_SIZE", "3")
    monkeypatch.setenv("TMALL_UPLOAD_RISK_COOLDOWN_SEC", "60")
    cfg = load_pace_config(None)
    assert cfg.before_upload_min_sec == 1.0
    assert cfg.before_upload_max_sec == 2.0
    assert cfg.upload_batch_size == 3
    assert cfg.risk_cooldown_sec == 60.0
    overridden = load_pace_config({"upload_batch_size": 0, "risk_cooldown_sec": 0})
    assert overridden.upload_batch_size == 0
    assert overridden.risk_cooldown_sec == 0.0
