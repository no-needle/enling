"""模拟维护排空和重启恢复，无需真实 SSH 或重启。"""

# types：模拟设备轮询信息。
from types import SimpleNamespace

# FastAPI TestClient：通过正常 HTTP 入口验证领取和续租。
from fastapi.testclient import TestClient

from taskhub_server.app import managed_update as update, store
from taskhub_server.app.main import create_app
from taskhub_server.app.routers.managed_update import retry


def test_update_drains_and_verifies_worker_after_server_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.delenv("TASKHUB_UPDATE_RESTART_TASK", raising=False)
    monkeypatch.setenv("TASKHUB_TOKEN", "test-gateway")
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS", '{"worker-a":"test-worker-key-longer-than-24"}')
    headers = {"X-Auth-Token": "test-gateway"}
    target = "a" * 40
    previous = "b" * 40
    events = []
    monkeypatch.setattr(update.deploy_local, "running_commit", lambda: previous)
    monkeypatch.setattr(update.deploy_local, "prepare", lambda config, target: "a" * 40)
    monkeypatch.setattr(update.deploy_local, "apply", lambda config, target: events.append(("apply", target)))
    monkeypatch.setattr(update.deploy_local, "restart", lambda config: events.append(("restart", config["service"])))
    path = tmp_path / "hub.db"
    address = "/dispatch/next?device_id=worker-a&timeout=0"
    config = {"path": "test", "service": "server-restart"}
    with TestClient(create_app(db_path=path)) as client:
        db = client.app.state.db
        with db.lock:
            first = store.create_dispatch_task(db.conn, job="doudian_publish")
            second = store.create_dispatch_task(db.conn, job="tmall_publish")
            db.conn.commit()
        claim = client.get(address, headers=headers).json()
        assert claim["task_id"] == first["task_id"]
        assert client.post("/api/admin/managed-update", headers=headers, json={
            "server": config, "workers": {},
        }).status_code == 403
        with db.lock:
            batch = update.start(db.conn, config, {"worker-a": config})["batch"]
        coordinator = update.Coordinator()
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "drain"
        assert client.get(address, headers=headers).status_code == 204
        try:
            update.confirm_stopped(db.conn, update.read(db.conn), claim["task_id"], "worker-a", "dispatch")
        except ValueError as exc:
            assert "租约仍有效" in str(exc)
        else:
            raise AssertionError("仍在租约内的任务不可核销")
        assert client.get("/tasks/next?channel=test&shop=test&timeout=0", headers=headers).status_code == 204
        receipt = {"task_id": claim["task_id"], "run_id": claim["run_id"]}
        assert client.post("/dispatch/renew", headers=headers, json=receipt).json()["renewed"]
        client.post("/dispatch/ack", headers=headers, json={**receipt, "ok": True}).raise_for_status()
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "prepare"
        prepared = SimpleNamespace(batch=batch, report="prepared", error="", boot="old", version=previous)
        update.worker_poll(db.conn, "worker-a", prepared)
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "workers"
        assert events == []
        restarted = SimpleNamespace(batch="", report="", error="", boot="new", version=target)
        update.worker_poll(db.conn, "worker-a", restarted)
        coordinator.tick(db)
        assert events == [("apply", target), ("restart", "server-restart")]
        assert update.read(db.conn)["phase"] == "server_restart"

    monkeypatch.setattr(update.deploy_local, "running_commit", lambda: target)
    with TestClient(create_app(db_path=path)) as client:
        db = client.app.state.db
        coordinator = update.Coordinator()
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "verify"
        assert client.get(address, headers=headers).status_code == 204
        poll_url = "/api/managed-update/poll"
        body = {"device": "worker-a", "boot": "new", "version": target}
        assert client.post(poll_url, headers=headers, json=body).status_code == 403
        worker_headers = {**headers, "X-Update-Key": "test-worker-key-longer-than-24"}
        wrong = {**body, "boot": "rolled-back", "version": previous}
        client.post(poll_url, headers=worker_headers, json=wrong).raise_for_status()
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "blocked"
        assert retry(SimpleNamespace(app=client.app))["phase"] == "workers"
        command = client.post(poll_url, headers=worker_headers, json=wrong).json()
        assert command["action"] == "apply" and command["target"] == target
        client.post(poll_url, headers=worker_headers, json=body).raise_for_status()
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "verify"
        assert len(events) == 2
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "complete"
        assert client.get(address, headers=headers).json()["task_id"] == second["task_id"]
