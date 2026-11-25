"""taskhub：URL 校验与请求组装（mock urlopen）。"""

from __future__ import annotations

import json
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest

from common.taskhub import TaskHubClient, TaskHubError


def test_base_url_rejects_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://hub.example.com/tasks")
    with pytest.raises(TaskHubError, match="不能带路径"):
        TaskHubClient()


def test_take_task_parses_json(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://hub.example.com")
    monkeypatch.setenv("TASKHUB_TOKEN", "tok")
    payload = {"task_id": "t1", "record_id": "rec1"}
    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(payload).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    with patch("urllib.request.urlopen", return_value=mock_resp) as mocked:
        hub = TaskHubClient()
        got = hub.take_task("抖音", "店", "bot", wait_seconds=1)
    assert got["task_id"] == "t1"
    assert got["status"] == "执行中"
    req = mocked.call_args[0][0]
    # urllib.Request 会把 header 名规范成 Title-Case / 小写变体
    header_blob = " ".join(f"{k}:{v}" for k, v in req.headers.items()).lower()
    assert "auth-token" in header_blob and "tok" in header_blob


def test_ack_requires_task_id(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://hub.example.com")
    hub = TaskHubClient(token="x")
    with pytest.raises(TaskHubError, match="task_id"):
        hub.ack_task({})
