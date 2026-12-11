"""用临时 SQLite 验证飞书准备的创建、领取、回报与过期行为。"""

# datetime 和 timedelta 提供可控的调度时钟，无需等待真实到点。
from datetime import datetime, timedelta, timezone

# pytest 构造每个测试独立的临时库，TestClient 通过实际 HTTP 路由测试。
import pytest
from fastapi.testclient import TestClient

from taskhub_server.app import schedule_util, store, task_logs
from taskhub_server.app.main import create_app

ENDPOINT = "/api/admin/dispatch-tasks"


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.delenv("TASKHUB_TOKEN", raising=False)
    monkeypatch.delenv("GATEWAY_TOKEN", raising=False)
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    clock = [datetime(2030, 1, 1, tzinfo=timezone.utc)]
    monkeypatch.setattr(store, "_now", lambda: schedule_util.format_iso(clock[0]))
    monkeypatch.setattr(store, "utc_now", lambda: clock[0])
    monkeypatch.setattr(schedule_util, "utc_now", lambda: clock[0])
    with TestClient(create_app(db_path=tmp_path / "hub.sqlite")) as client:
        yield client, clock


def _take(client, device):
    return client.get("/dispatch/next", params={"device_id": device, "timeout": 0})


def _ack(client, claim, **outcome):
    return client.post("/dispatch/ack", json={
        "task_id": claim["task_id"], "leased_until": claim["leased_until"],
        "run_id": claim["run_id"], **outcome,
    }).json()


@pytest.mark.parametrize("schedule_type", ["immediate", "once_at", "cron"])
def test_preparation_and_publication_share_device_and_deadline(hub, schedule_type):
    client, clock = hub
    starts = clock[0] + timedelta(minutes=5)
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish", "prepare_feishu": True,
        "payload": {"task_param": {"record_id": "  rec-test  "}},
        "schedule_type": schedule_type,
        "schedule_expr": {"immediate": "", "once_at": starts.isoformat(), "cron": "*/5 * * * *"}[schedule_type],
        "assign_device": True, "device_ids": ["box-a", "box-b"], "expire_in_sec": 600,
    })
    assert response.status_code == 200, response.text
    parent = response.json()
    assert parent["schedule_type"] == schedule_type
    if schedule_type != "immediate":
        assert _take(client, "box-a").status_code == 204
        clock[0] = starts
    assert _take(client, "foreign-box").status_code == 204
    claim = _take(client, "box-b").json()
    assert claim["task_id"] == parent["task_id"]
    assert claim["payload"]["source"]["record_id"] == "rec-test"
    done = _ack(client, claim, ok=True, result={"task_param": {"记录id": "rec-test"}})
    child = _take(client, "box-a").json()
    assert child["task_id"] == done["payload"]["downstream_task_id"]
    assert child["payload"]["prepared_upstream_task_id"] == parent["task_id"]
    tasks = client.get(ENDPOINT).json()["items"]
    child_meta = next(task for task in tasks if task["task_id"] == child["task_id"])
    assert child_meta["schedule_type"] == "immediate"
    assert child_meta["expires_at"] == parent["expires_at"] == "2030-01-01T00:10:00.000000Z"


def test_expired_preparation_ack_does_not_create_child(hub):
    client, clock = hub
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish", "prepare_feishu": True,
        "payload": {"record_id": "rec-test"}, "expire_in_sec": 10,
    })
    assert response.status_code == 200, response.text
    claim = _take(client, "box-a").json()
    clock[0] += timedelta(seconds=10)
    result = _ack(client, claim, ok=True, result={"task_param": {"记录id": "rec-test"}})
    assert result["status"] == "失败"
    assert result["error"] == "expired"
    assert len(client.get(ENDPOINT).json()["items"]) == 1


def test_blank_record_id_is_rejected_at_creation(hub):
    client, _ = hub
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish", "prepare_feishu": True,
        "payload": {"record_id": " ", "task_param": {"record_id": ""}},
    })
    assert response.status_code == 400
    assert "record_id" in response.json()["detail"]
    assert client.get(ENDPOINT).json()["items"] == []


@pytest.mark.parametrize("result_key", ["", "product"])
def test_custom_upstream_reports_mapping_failure(hub, result_key):
    client, _ = hub
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish",
        "upstream": {"job": "doudian_publish", "result_key": result_key},
    })
    assert response.status_code == 200, response.text
    claim = _take(client, "box-a").json()
    result = _ack(client, claim, ok=True, result={"other": 1} if result_key else None)
    assert result["status"] == "失败"
    assert ("缺少配置的输出字段" if result_key else "未返回可用结果") in result["error"]
    assert len(client.get(ENDPOINT).json()["items"]) == 1


def test_task_and_run_return_actual_execution_timing(hub):
    client, _ = hub
    response = client.post(ENDPOINT, json={"job": "doudian_publish"})
    assert response.status_code == 200, response.text
    task = response.json()
    assert client.get(f"{ENDPOINT}/{task['task_id']}").json() == task
    assert all(task[key] is None for key in ("started_at", "finished_at", "duration_sec"))

    claim = _take(client, "box-a").json()
    running = client.get(ENDPOINT).json()["items"][0]
    assert running["started_at"] is not None
    assert running["finished_at"] is None
    assert running["duration_sec"] is None

    done = _ack(client, claim, ok=True, result={})
    duplicate = _ack(client, claim, ok=True, result={})
    assert all(duplicate[key] == done[key] for key in ("started_at", "finished_at", "duration_sec"))
    assert done["started_at"] == running["started_at"]
    assert done["finished_at"] >= done["started_at"]
    assert done["duration_sec"] == done["finished_at"] - done["started_at"]
    runs = client.get(f"{ENDPOINT}/{task['task_id']}/runs").json()["items"]
    assert len(runs) == 1
    assert runs[0]["id"] == claim["run_id"]
    assert all(runs[0][key] == done[key] for key in ("started_at", "finished_at", "duration_sec"))

    assert client.post(f"{ENDPOINT}/{task['task_id']}/requeue").status_code == 200
    second = _take(client, "box-b").json()
    assert second["run_id"] != claim["run_id"]
    latest = client.get(ENDPOINT).json()["items"][0]
    assert latest["started_at"] >= done["started_at"]
    assert latest["finished_at"] is None
    assert latest["duration_sec"] is None


def test_publish_success_after_deadline_before_cleanup(hub):
    client, clock = hub
    response = client.post(ENDPOINT, json={"job": "doudian_publish", "expire_in_sec": 10})
    assert response.status_code == 200, response.text
    claim = _take(client, "box-a").json()
    clock[0] += timedelta(seconds=10)
    done = _ack(client, claim, ok=True, result={})
    assert done["status"] == "成功"
    assert done["finished_at"] is not None
