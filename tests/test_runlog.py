"""应用运行日志：落盘与 48h 清理。"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pytest

from common import runlog


@pytest.fixture(autouse=True)
def _reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("APP_LOG_RETENTION_HOURS", "48")
    runlog.reset_run_log_for_tests()
    yield
    runlog.reset_run_log_for_tests()


def test_ensure_run_log_writes_file(tmp_path: Path):
    path = runlog.ensure_run_log("demo_job", also_console=False)
    assert path.is_file()
    assert path.parent.name == "demo_job"
    log = runlog.get_logger("demo_job")
    log.info("hello-step")
    # FileHandler 缓冲：强制 flush
    for h in logging.getLogger("app").handlers:
        h.flush()
    text = path.read_text(encoding="utf-8")
    assert "hello-step" in text
    assert "run_log ready" in text


def test_ensure_reuses_same_run():
    p1 = runlog.ensure_run_log("same", also_console=False)
    p2 = runlog.ensure_run_log("same", also_console=False)
    assert p1 == p2


def test_ensure_preserves_marked_handlers():
    """换应用日志文件时保留 preserve_on_reset Handler（任务运行日志采集依赖此行为）。"""
    root = logging.getLogger("app")
    runlog.ensure_run_log("scheduler_like", also_console=False)

    class Keep(logging.Handler):
        preserve_on_reset = True

        def __init__(self):
            super().__init__()
            self.records = []

        def emit(self, record):
            self.records.append(record.getMessage())

    keep = Keep()
    root.addHandler(keep)
    # 切到业务 app 名会清空并重建 FileHandler，但应保留 keep。
    runlog.ensure_run_log("doudian_publish_like", also_console=False)
    assert keep in root.handlers
    runlog.get_logger("job").info("captured-by-task-log")
    for h in root.handlers:
        h.flush()
    assert any("captured-by-task-log" in m for m in keep.records)


def test_cleanup_expired(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "logs"
    app_dir = root / "oldapp"
    app_dir.mkdir(parents=True)
    old = app_dir / "old.log"
    old.write_text("x", encoding="utf-8")
    stale = time.time() - 50 * 3600
    import os

    os.utime(old, (stale, stale))
    monkeypatch.setenv("APP_LOG_DIR", str(root))
    monkeypatch.setenv("APP_LOG_RETENTION_HOURS", "48")
    n = runlog.cleanup_expired_logs()
    assert n >= 1
    assert not old.exists()


def test_run_job_attaches_log_file(monkeypatch: pytest.MonkeyPatch):
    from apps.registry import JOBS, run_job

    def _fake(_payload):
        return {"ok": True, "job": "log_probe"}

    monkeypatch.setitem(JOBS, "log_probe", _fake)
    runlog.reset_run_log_for_tests()
    out = run_job("log_probe", {"mode": "once"})
    assert out["ok"] is True
    assert out.get("log_file")
    assert Path(out["log_file"]).is_file()
