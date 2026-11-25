"""影刀 module3 过渡 API（mock，不连外网）。"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from common.taskhub import (
    取任务,
    更新任务状态,
    查看队列,
    reset_default_client,
)
from common.taskhub.yingdao_queue import list_queue


@pytest.fixture(autouse=True)
def _env_and_reset(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://hub.example.com")
    monkeypatch.setenv("TASKHUB_TOKEN", "tok")
    reset_default_client()
    yield
    reset_default_client()


def _mock_json(payload: dict | list | None):
    mock_resp = MagicMock()
    body = b"" if payload is None else json.dumps(payload).encode("utf-8")
    mock_resp.read.return_value = body
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    return mock_resp


def test_查看队列_items():
    with patch(
        "urllib.request.urlopen",
        return_value=_mock_json({"items": [{"link_no": "L1"}]}),
    ):
        items = 查看队列("抖音", "店", 状态="排队中")
    assert items[0]["link_no"] == "L1"
    assert list_queue is 查看队列


def test_取任务_and_ack():
    with patch(
        "urllib.request.urlopen",
        return_value=_mock_json({"task_id": "t1"}),
    ):
        task = 取任务("抖音", "店", "bot", wait_seconds=1)
    assert task["task_id"] == "t1"
    assert task["status"] == "执行中"

    with patch(
        "urllib.request.urlopen",
        return_value=_mock_json({"ok": True}),
    ) as mocked:
        更新任务状态(task, 成功=True)
    req = mocked.call_args[0][0]
    assert req.get_method() == "POST"
