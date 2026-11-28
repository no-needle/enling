# -*- coding: utf-8 -*-
"""调度 take/ack 与 normalize_dispatch_envelope（mock urlopen）。"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from common.taskhub import TaskHubClient, TaskHubError, normalize_dispatch_envelope


def test_normalize_envelope_nested_payload():
    env = normalize_dispatch_envelope(
        {
            "task_id": "t1",
            "job": "doudian_publish",
            "device_id": "waai004",
            "env_packages": ["doudian"],
            "payload": {"mode": "once", "task_params": {"shop": "A"}},
        }
    )
    assert env["task_id"] == "t1"
    assert env["job"] == "doudian_publish"
    assert env["device_id"] == "waai004"
    assert env["env_packages"] == ["doudian"]
    assert env["payload"]["mode"] == "once"
    assert env["payload"]["task_params"]["shop"] == "A"


def test_normalize_envelope_flat_fields_into_payload():
    env = normalize_dispatch_envelope(
        {
            "task_id": "t2",
            "job": "other_job",
            "device_id": "dev1",
            "packages": "bianjie",
            "mode": "once",
            "foo": 1,
        }
    )
    assert env["env_packages"] == ["bianjie"]
    assert env["payload"] == {"mode": "once", "foo": 1}


def test_normalize_envelope_requires_job():
    with pytest.raises(TaskHubError, match="job"):
        normalize_dispatch_envelope({"task_id": "x", "payload": {}})


def test_take_dispatch_task_parses_json(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://hub.example.com")
    monkeypatch.setenv("TASKHUB_TOKEN", "tok")
    payload = {
        "task_id": "d1",
        "job": "doudian_publish",
        "device_id": "waai004",
        "payload": {"mode": "once"},
    }
    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(payload).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    with patch("urllib.request.urlopen", return_value=mock_resp) as mocked:
        hub = TaskHubClient()
        got = hub.take_dispatch_task("waai004", wait_seconds=1)
    assert got["task_id"] == "d1"
    assert got["status"] == "执行中"
    assert got["device_id"] == "waai004"
    req = mocked.call_args[0][0]
    assert "/dispatch/next" in req.full_url
    assert "device_id=waai004" in req.full_url


def test_take_dispatch_requires_device_id(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://hub.example.com")
    hub = TaskHubClient(token="x")
    with pytest.raises(TaskHubError, match="device_id"):
        hub.take_dispatch_task("  ")


def test_ack_dispatch_requires_task_id(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://hub.example.com")
    hub = TaskHubClient(token="x")
    with pytest.raises(TaskHubError, match="task_id"):
        hub.ack_dispatch_task({})
