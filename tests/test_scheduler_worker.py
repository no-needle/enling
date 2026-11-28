# -*- coding: utf-8 -*-
"""scheduler Worker：mock 调度队列 → run_job → ack。"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from scheduler.worker import process_one_dispatch, resolve_device_id, run_worker


def test_resolve_device_id_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("DEVICE_ID", raising=False)
    monkeypatch.delenv("SCHEDULER_DEVICE_ID", raising=False)
    with pytest.raises(ValueError, match="DEVICE_ID"):
        resolve_device_id()
    monkeypatch.setenv("DEVICE_ID", "waai004")
    assert resolve_device_id() == "waai004"
    assert resolve_device_id("override") == "override"


def test_process_one_dispatch_routes_to_run_job(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_run_job(job: str, payload: dict[str, Any]) -> dict[str, Any]:
        calls.append((job, payload))
        return {"ok": True, "echo": payload}

    monkeypatch.setattr("scheduler.worker.run_job", fake_run_job)
    monkeypatch.setattr("scheduler.worker.load_envs", lambda *a, **k: None)
    monkeypatch.setattr(
        "scheduler.worker.ensure_builtin_jobs_loaded", lambda: None
    )

    hub = MagicMock()
    raw = {
        "task_id": "tid-1",
        "job": "doudian_publish",
        "device_id": "waai004",
        "env_packages": ["doudian"],
        "payload": {"mode": "once", "task_params": {"shop": "S"}},
    }
    summary = process_one_dispatch(hub, raw, log=MagicMock())
    assert summary["ok"] is True
    assert summary["job"] == "doudian_publish"
    assert calls == [
        ("doudian_publish", {"mode": "once", "task_params": {"shop": "S"}})
    ]
    hub.ack_dispatch_task.assert_called_once_with("tid-1", ok=True, error="")


def test_process_one_unknown_job_acks_failure(monkeypatch: pytest.MonkeyPatch):
    from apps.registry import JobRegistryError

    def boom(job: str, payload: dict[str, Any]) -> dict[str, Any]:
        raise JobRegistryError(f"未知任务: {job}")

    monkeypatch.setattr("scheduler.worker.run_job", boom)
    monkeypatch.setattr("scheduler.worker.load_envs", lambda *a, **k: None)
    monkeypatch.setattr(
        "scheduler.worker.ensure_builtin_jobs_loaded", lambda: None
    )

    hub = MagicMock()
    summary = process_one_dispatch(
        hub,
        {"task_id": "tid-x", "job": "no_such_job", "payload": {}},
        log=MagicMock(),
    )
    assert summary["ok"] is False
    assert "JobRegistryError" in summary["error"]
    hub.ack_dispatch_task.assert_called_once()
    args, kwargs = hub.ack_dispatch_task.call_args
    assert args[0] == "tid-x"
    assert kwargs["ok"] is False


def test_run_worker_one_task_then_empty(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DEVICE_ID", "dev-test")

    hub = MagicMock()
    hub.take_dispatch_task.side_effect = [
        {
            "task_id": "a1",
            "job": "demo_job",
            "payload": {"x": 1},
        },
        None,
    ]

    monkeypatch.setattr(
        "scheduler.worker.run_job",
        lambda job, payload: {"ok": True, "job": job, "payload": payload},
    )
    monkeypatch.setattr("scheduler.worker.load_envs", lambda *a, **k: None)
    monkeypatch.setattr(
        "scheduler.worker.ensure_builtin_jobs_loaded", lambda: None
    )

    out = run_worker(
        wait_seconds=1,
        max_tasks=0,
        exit_when_empty=True,
        hub=hub,
    )
    assert out["device_id"] == "dev-test"
    assert out["processed"] == 1
    assert out["ok_count"] == 1
    assert out["fail_count"] == 0
    hub.ack_dispatch_task.assert_called_once_with("a1", ok=True, error="")
