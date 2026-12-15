"""模拟维护排空和重启恢复，无需真实 SSH 或重启。"""

# types：模拟设备轮询信息。
from types import SimpleNamespace

# FastAPI TestClient：通过正常 HTTP 入口验证领取和续租。
from fastapi.testclient import TestClient

from taskhub_server.app import main as server_main, managed_update as update, store
from taskhub_server.app.main import create_app
from taskhub_server.app.routers.managed_update import retry


def test_update_drains_and_verifies_worker_after_server_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.delenv("TASKHUB_UPDATE_RESTART_TASK", raising=False)
    monkeypatch.delenv("TASKHUB_UPDATE_DOCKER_KEY", raising=False)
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


def test_idle_workers_update_in_parallel_while_another_worker_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-gateway")
    headers = {"X-Auth-Token": "test-gateway"}
    with TestClient(create_app(db_path=tmp_path / "hub.db")) as client:
        db = client.app.state.db
        with db.lock:
            task = store.create_dispatch_task(db.conn, job="doudian_publish")
            db.conn.commit()
            # 已有任务可自然结束，维护开始后不再补领其他并发任务。
            assert store.take_dispatch_task(db.conn, device_id="worker-b")["task_id"] == task["task_id"]
            batch = update.start(
                db.conn, None, {
                    "worker-a": {"path": "repo", "service": "restart"},
                    "worker-b": {"path": "repo", "service": "restart"},
                    "worker-c": {"path": "repo", "service": "restart"},
                },
                scope="worker",
            )["batch"]
            coordinator = update.Coordinator()
            coordinator.tick(db)
            assert update.read(db.conn)["phase"] == "workers"
        url = "/dispatch/next?timeout=0&device_id="
        assert client.get(url + "worker-b", headers=headers).status_code == 204

        with db.lock:
            report = SimpleNamespace(batch="", report="", error="", boot="old", version="", target="a" * 40)
            assert not update.worker_poll(db.conn, "worker-b", report)
            assert update.worker_poll(db.conn, "worker-a", report)["action"] == "prepare"
            assert update.worker_poll(db.conn, "worker-c", report)["action"] == "prepare"
            assert update.paused(db.conn, "worker-a")
            assert update.paused(db.conn, "worker-c")
            assert update.paused(db.conn, "worker-b")
            report.batch, report.report = batch, "prepared"
            update.worker_poll(db.conn, "worker-a", report)
            coordinator.tick(db)
            report.report = "restarting"
            update.worker_poll(db.conn, "worker-a", report)
            report.batch, report.report, report.boot = "", "", "new"
            report.version = "a" * 40
            update.worker_poll(db.conn, "worker-a", report)
            coordinator.tick(db)
            assert update.read(db.conn)["phase"] == "workers"
            assert not update.paused(db.conn, "worker-a")


def test_daily_server_update_triggers_once_after_agent_is_ready(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setattr(update, "deployment_mode", lambda: "docker")
    clock = SimpleNamespace(now=lambda tz: SimpleNamespace(
        strftime=lambda fmt: "03:00", date=lambda: SimpleNamespace(isoformat=lambda: "2026-12-14"),
    ))
    monkeypatch.setattr(update, "datetime", clock)
    with TestClient(create_app(db_path=tmp_path / "hub.db")) as client:
        db = client.app.state.db
        with db.lock:
            update.save(db.conn, {"schedule": {"enabled": True, "time": "03:00", "mode": "docker"}})
            coordinator = update.Coordinator()
            coordinator.tick(db)
            assert not update.paused(db.conn)
            coordinator.tick(db, docker_ready=True)
            state = update.read(db.conn)
            assert state["scope"] == "server"
            assert state["workers"] == {}
            assert update.paused(db.conn)
            assert state["schedule"]["last_started"] == "2026-12-14"
            update.phase(state, "complete")
            update.save(db.conn, state)
            coordinator.tick(db, docker_ready=True)
            assert update.read(db.conn)["phase"] == "complete"


def test_docker_update_waits_for_host_deploy_and_fresh_worker_report(tmp_path, monkeypatch):
    """网关重启后仍关闭领单，直到宿主机和选中 Worker 均确认目标版本。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-gateway")
    monkeypatch.setenv("TASKHUB_ADMIN_USER", "docker-test-admin")
    monkeypatch.setenv("TASKHUB_ADMIN_PASSWORD", "test-password-for-docker")
    monkeypatch.setenv("TASKHUB_UPDATE_DOCKER_KEY", "test-docker-key-longer-than-24")
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS", '{"waai004":"test-worker-key-longer-than-24"}')
    # 通过真实接口维护状态，手动推进 tick，避免后台循环影响断言顺序。
    monkeypatch.setattr(server_main, "deployment_mode", lambda: "disabled")
    previous = "b" * 40
    target = "a" * 40
    monkeypatch.setattr(update, "docker_revision", lambda: previous)
    host = {"X-Auth-Token": "test-gateway", "X-Update-Key": "test-docker-key-longer-than-24"}
    worker = {**host, "X-Update-Key": "test-worker-key-longer-than-24"}
    host_url = "/api/managed-update/docker/poll"
    worker_url = "/api/managed-update/poll"
    admin_url = "/api/admin/managed-update"
    address = "/dispatch/next?device_id=waai004&timeout=0"
    path = tmp_path / "docker.db"

    with TestClient(create_app(db_path=path)) as client:
        db = client.app.state.db
        login = client.post("/api/auth/login", json={
            "username": "docker-test-admin", "password": "test-password-for-docker",
        }).json()
        admin = {"Authorization": f"Bearer {login['access_token']}"}
        config = {"server": None, "workers": {"waai004": {"path": "repo", "service": "restart"}}}
        assert client.get(admin_url, headers=admin).json()["deployment_mode"] == "docker"
        assert client.post(admin_url, headers=admin, json=config).status_code == 409
        assert client.post(host_url, headers=worker, json={}).status_code == 403
        assert client.post(host_url, headers=host, json={}).json() == {}
        batch = client.post(admin_url, headers=admin, json=config).json()["batch"]
        with db.lock:
            queued = store.create_dispatch_task(db.conn, job="doudian_publish")
            db.conn.commit()

        coordinator = update.Coordinator()
        coordinator.tick(db)
        command = client.post(host_url, headers=host, json={}).json()
        assert command["batch"] == batch and command["action"] == "prepare"
        assert command["version"] == previous
        prepare = {"batch": batch, "command_id": command["command_id"], "report": "prepared", "target": target}
        stale = {**prepare, "command_id": "expired"}
        assert client.post(host_url, headers=host, json=stale).json() == command
        assert client.post(host_url, headers=host, json=prepare).json() == {}
        assert client.post(host_url, headers=host, json={}).json() == {}
        worker_config = {"device": "waai004", "boot": "old", "version": previous}
        assert client.post(worker_url, headers=worker, json=worker_config).json()["action"] == "prepare"
        client.post(worker_url, headers=worker, json={**worker_config, "batch": batch, "report": "prepared"}).raise_for_status()
        coordinator.tick(db)
        assert client.post(host_url, headers=host, json={}).json() == {}
        worker_restarted = {"device": "waai004", "boot": "new", "version": target}
        client.post(worker_url, headers=worker, json=worker_restarted).raise_for_status()
        coordinator.tick(db)
        command = client.post(host_url, headers=host, json={}).json()
        assert command["action"] == "apply" and command["target"] == target
        assert client.get(address, headers=host).status_code == 204
        deployed = {"batch": batch, "command_id": command["command_id"], "report": "deployed", "target": target}

    monkeypatch.setattr(update, "docker_revision", lambda: target)
    monkeypatch.setattr(server_main, "docker_revision", lambda: target)
    with TestClient(create_app(db_path=path)) as client:
        db = client.app.state.db
        coordinator = update.Coordinator()
        assert client.get("/health").json()["revision"] == target
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "server_restart"
        assert client.get(address, headers=host).status_code == 204
        assert client.post(host_url, headers=host, json={**deployed, "target": previous}).status_code == 409
        assert client.post(host_url, headers=host, json=deployed).json() == {}
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "verify"
        assert client.get(address, headers=host).status_code == 204
        client.post(worker_url, headers=worker, json=worker_restarted).raise_for_status()
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "complete"
        assert client.get(address, headers=host).json()["task_id"] == queued["task_id"]


def test_docker_preflight_failure_pauses_and_retries_with_a_new_command(tmp_path, monkeypatch):
    """预检失败保持暂停，重试后旧回报不能改变新命令。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-gateway")
    monkeypatch.setenv("TASKHUB_UPDATE_DOCKER_KEY", "test-docker-key-longer-than-24")
    monkeypatch.setattr(server_main, "deployment_mode", lambda: "disabled")
    monkeypatch.setattr(update, "docker_revision", lambda: "a" * 40)
    host = {"X-Auth-Token": "test-gateway", "X-Update-Key": "test-docker-key-longer-than-24"}
    url = "/api/managed-update/docker/poll"
    with TestClient(create_app(db_path=tmp_path / "docker-failure.db")) as client:
        db = client.app.state.db
        batch = update.start(db.conn, None, {}, mode="docker")["batch"]
        coordinator = update.Coordinator()
        coordinator.tick(db)
        first = client.post(url, headers=host, json={}).json()
        feedback = {"batch": batch, "command_id": first["command_id"], "error": "Git fetch 失败"}
        assert client.post(url, headers=host, json=feedback).json() == {}
        assert update.read(db.conn)["phase"] == "blocked"
        assert update.read(db.conn)["error"] == "Git fetch 失败"
        assert update.paused(db.conn)
        assert retry(SimpleNamespace(app=client.app))["phase"] == "drain"
        coordinator.tick(db)
        second = client.post(url, headers=host, json=feedback).json()
        assert second["command_id"] != first["command_id"]
        assert second["action"] == "prepare"
        assert update.read(db.conn)["phase"] == "server_check"


def test_long_drain_does_not_consume_worker_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    with TestClient(create_app(db_path=tmp_path / "hub.db")) as client:
        db = client.app.state.db
        with db.lock:
            coordinator = update.Coordinator()
            clock = [1000]
            monkeypatch.setattr(update, "time", SimpleNamespace(time=lambda: clock[0]))
            task = store.create_dispatch_task(db.conn, job="doudian_publish")
            db.conn.commit()
            claim = store.take_dispatch_task(db.conn, device_id="box")
            update.start(db.conn, None, {"box": {}}, scope="worker")
            clock[0] += 1800
            coordinator.tick(db)
            store.ack_dispatch_task(db.conn, task["task_id"], ok=True, run_id=claim["run_id"])
            coordinator.tick(db)
            assert update.read(db.conn)["workers"]["box"]["status"] == "等待"
            clock[0] += 601
            coordinator.tick(db)
            assert update.read(db.conn)["workers"]["box"]["status"] == "失败"
            assert not update.paused(db.conn, "box")


def test_failed_update_only_releases_before_apply(tmp_path, monkeypatch):
    """已发出安装命令后即使重试预检失败，也不能把版本未核验的设备放回队列。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    with TestClient(create_app(db_path=tmp_path / "hub.db")) as client:
        db = client.app.state.db
        with db.lock:
            state = update.start(db.conn, None, {"a": {}, "b": {}}, scope="worker")
            body = SimpleNamespace(batch=state["batch"], version="old", boot="first",
                                   report="", error="", target="a" * 40)
            for device in ("a", "b"):
                assert update.worker_poll(db.conn, device, body)["action"] == "prepare"
            body.report = "prepared"
            assert update.worker_poll(db.conn, "b", body)["action"] == "apply"
            body.error = "更新失败"
            for device in ("a", "b"):
                update.worker_poll(db.conn, device, body)
            assert not update.paused(db.conn, "a")
            assert update.paused(db.conn, "b")


def test_server_drain_aborts_on_lost_owner(tmp_path, monkeypatch):
    """失联不应锁住全局领单，也不能把可能已提交的商品再次发给其他设备。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    with TestClient(create_app(db_path=tmp_path / "hub.db")) as client:
        db = client.app.state.db
        with db.lock:
            task = store.create_dispatch_task(db.conn, job="tmall_publish")
            db.conn.commit()
            store.take_dispatch_task(db.conn, device_id="box")
            update.start(db.conn, None, {}, mode="docker", scope="server")
            db.conn.execute("UPDATE dispatch_tasks SET leased_until=NULL WHERE task_id=?", (task["task_id"],))
            db.conn.commit()
        update.Coordinator().tick(db)
        with db.lock:
            state = update.read(db.conn)
            assert state["phase"] == "aborted" and not update.paused(db.conn)
            assert "box" in state["error"] and task["task_id"] in state["error"]
            store.reclaim_expired_leases(db.conn)
            assert store.get_dispatch_by_id(db.conn, task["task_id"])["status"] == "失败"
