"""模拟维护排空和重启恢复，无需真实 SSH 或重启。"""

# types：模拟设备轮询信息。
from types import SimpleNamespace

# FastAPI TestClient：通过正常 HTTP 入口验证领取和续租。
from fastapi.testclient import TestClient

from taskhub_server.app import catalog, main as server_main, managed_update as update, store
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
        assert client.get("/tasks/next?channel=test&shop=test&timeout=0", headers=headers).status_code == 404
        receipt = {"task_id": claim["task_id"], "run_id": claim["run_id"]}
        assert client.post("/dispatch/renew", headers=headers, json=receipt).json()["renewed"]
        client.post("/dispatch/ack", headers=headers, json={**receipt, "ok": True}).raise_for_status()
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "prepare"
        prepared = SimpleNamespace(batch=batch, report="prepared", error="", boot="old", version=previous)
        with db.lock:
            update.worker_poll(db.conn, "worker-a", prepared)
        coordinator.tick(db)
        assert update.read(db.conn)["phase"] == "workers"
        assert events == []
        restarted = SimpleNamespace(batch="", report="", error="", boot="new", version=target)
        with db.lock:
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
        # 已存在的混合批次仍等重启后的心跳，但各机运行提交不同不能触发再次安装。
        independent = {**body, "version": previous}
        assert client.post(poll_url, headers=worker_headers, json=independent).json() == {}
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
    # 模拟宿主机离线跨过触发分钟，恢复后应补跑一次。
    actual = update.datetime
    minute = 0
    clock = SimpleNamespace(now=lambda tz: actual(2026, 12, 14, 3, minute, tzinfo=tz))
    monkeypatch.setattr(update, "datetime", clock)
    with TestClient(create_app(db_path=tmp_path / "hub.db")) as client:
        db = client.app.state.db
        with db.lock:
            update.save(db.conn, {"schedule": {"enabled": True, "time": "03:00", "mode": "docker"}})
            attempt = update.start(db.conn, None, {"busy": {}}, scope="worker")["batch"]
            coordinator = update.Coordinator()
            coordinator.tick(db)
            assert not update.paused(db.conn)
            minute = 12
            coordinator.tick(db, docker_ready=True)
            state = update.read(db.conn)
            assert state["scope"] == "server"
            assert state["workers"]["busy"]["batch"] == attempt
            assert update.paused(db.conn)
            assert state["schedule"]["last_started"] == "2026-12-14"
            update.phase(state, "complete")
            update.save(db.conn, state)
            coordinator.tick(db, docker_ready=True)
            assert update.read(db.conn)["phase"] == "complete"
            assert update.paused(db.conn, "busy") and not update.paused(db.conn, "other")


def test_server_schedule_window():
    """跨午夜仍归属计划日，已执行、超时和事后新建的计划不能补跑。"""
    now = update.datetime(2026, 12, 15, 0, 10, tzinfo=update.timezone(update.timedelta(hours=8)))
    schedule = {"time": "23:55"}
    assert update._due_date(schedule, now) == "2026-12-14"
    assert not update._due_date(schedule, now + update.timedelta(minutes=16))
    assert not update._due_date(dict(schedule, last_started="2026-12-14"), now)
    assert not update._due_date(dict(schedule, configured_at=now.timestamp()), now)


def test_docker_update_waits_for_host_deploy_and_fresh_worker_report(tmp_path, monkeypatch):
    """旧混合批次兼容宿主机部署确认和 Worker 重连。"""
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
        # TestClient 有真实的后台队列维护线程。直接模拟路由写库时同样需要持有连接锁。
        with db.lock:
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
    """已发出安装命令后，等待确认进程重启或管理员主动结束。"""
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


def test_worker_attempts_use_local_targets_and_fresh_boot(tmp_path, monkeypatch):
    """同批机器可跟踪不同分支。即使版本没变，也必须等到新进程真实回连。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    with TestClient(create_app(db_path=tmp_path / "isolated.db")) as client:
        db = client.app.state.db
        with db.lock:
            conn = db.conn
            update.start(conn, None, {"a": {}, "b": {}}, scope="worker")
            report = SimpleNamespace(batch="", report="", error="", boot="first", version="a" * 40)
            for name in ("a", "b"):
                report.batch, report.report = "", ""
                check = update.worker_poll(conn, name, report)
                assert check["action"] == "prepare" and not check["target"]
                report.batch, report.report, report.target = check["batch"], "prepared", name * 40
                apply = update.worker_poll(conn, name, report)
                assert apply["action"] == "apply" and apply["target"] == name * 40
                report.report = "restarting"
                assert update.worker_poll(conn, name, report) == {}
                assert update.worker_poll(conn, name, report) == {}
                assert update.paused(conn, name)
            report.batch, report.report, report.boot = "", "", "second"
            for name in ("a", "b"):
                assert update.worker_poll(conn, name, report) == {}
                assert not update.paused(conn, name)
            assert update.read(conn)["phase"] == "complete"


def test_worker_admin_controls_are_bound_to_device_attempt(tmp_path, monkeypatch):
    """失败、重试、取消以及迟到的回报都只能影响操作所指的设备和那一次安装。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_ADMIN_USER", "update-test")
    monkeypatch.setenv("TASKHUB_ADMIN_PASSWORD", "test-password-for-update")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-gateway")
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS", '{"worker-test":"test-worker-key-longer-than-24"}')
    monkeypatch.setattr(update, "deployment_mode", lambda: "disabled")
    url = "/api/admin/managed-update"
    with TestClient(create_app(db_path=tmp_path / "admin.db")) as client:
        db = client.app.state.db
        with db.lock:
            catalog.create_device(db.conn, device_id="worker-test")
            db.conn.commit()
        login = client.post("/api/auth/login", json={
            "username": "update-test", "password": "test-password-for-update",
        }).json()
        headers = {"Authorization": f"Bearer {login['access_token']}"}
        data = {"scope": "worker", "workers": {"worker-test": {"path": "repo"}}}
        batch = client.post(url, headers=headers, json=data).json()["workers"]["worker-test"]["batch"]
        assert client.post(url, headers=headers, json=data).status_code == 409
        # 另一窗口可能刚刚完成 Server 更新。旧的“结束维护”不能落到新 Worker 批次。
        assert client.post(url + "/abort", headers=headers, json={"batch": "stale"}).status_code == 409
        body = {"device": "worker-test", "action": "cancel", "batch": batch}
        action = url + "/worker-action"
        assert client.post(action, headers={"X-Auth-Token": "test-gateway"}, json=body).status_code == 403
        report = SimpleNamespace(batch=batch, report="", error="", boot="old", version="", target="a" * 40)
        with db.lock:
            update.worker_poll(db.conn, "worker-test", report)
            report.report = "prepared"
            assert update.worker_poll(db.conn, "worker-test", report)["action"] == "apply"
        assert client.post(action, headers=headers, json=body).status_code == 409
        with db.lock:
            report.error = "重启任务不可用"
            update.worker_poll(db.conn, "worker-test", report)
            assert update.paused(db.conn, "worker-test")
            update.start(db.conn, None, {"another": {}}, scope="worker")
        state = client.get(url, headers=headers).json()
        assert state["worker_active"] and not state["server_active"]
        assert state["workers"]["worker-test"]["status"] == "失败"
        retry_data = {**body, "action": "retry"}
        client.post(action, headers=headers, json=retry_data).raise_for_status()
        assert client.post(action, headers=headers, json=body).status_code == 409
        with db.lock:
            assert update.worker_poll(db.conn, "worker-test", report) == {}
            report.batch, report.report, report.error = "", "", ""
            check = update.worker_poll(db.conn, "worker-test", report)
            assert check["batch"] != batch and not check["target"]
            body["batch"] = check["batch"]
        client.post(action, headers=headers, json=body).raise_for_status()
        assert not update.paused(db.conn, "worker-test") and update.paused(db.conn, "another")
        with db.lock:
            report.batch, report.report = body["batch"], "prepared"
            assert update.worker_poll(db.conn, "worker-test", report) == {}
            report.report = "restarting"
            assert update.worker_poll(db.conn, "worker-test", report)["action"] == "discard"
        # 安装后失败允许单独结束，不能被其他设备的活动状态卡住。
        new = client.post(url, headers=headers, json=data).json()["workers"]["worker-test"]
        body["batch"] = report.batch = new["batch"]
        with db.lock:
            report.report = ""
            update.worker_poll(db.conn, "worker-test", report)
            report.report = "prepared"
            update.worker_poll(db.conn, "worker-test", report)
            report.report, report.error = "", "安装失败"
            update.worker_poll(db.conn, "worker-test", report)
            assert update.paused(db.conn, "worker-test")
        client.post(action, headers=headers, json=body).raise_for_status()
        assert not update.paused(db.conn, "worker-test") and update.paused(db.conn, "another")


def test_server_and_workers_can_overlap_and_finish_separately(tmp_path, monkeypatch):
    """Docker 只检查自己的部署，重建前后的 Worker 进度独立保存。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setattr(update, "deployment_mode", lambda: "docker")
    monkeypatch.setattr(update, "docker_revision", lambda: "a" * 40)
    with TestClient(create_app(db_path=tmp_path / "overlap.db")) as client:
        db = client.app.state.db
        with db.lock:
            conn = db.conn
            coordinator = update.Coordinator()
            first = update.start(conn, None, {"a": {}}, scope="worker")["batch"]
            server = update.start(conn, None, {}, mode="docker", scope="server")
            coordinator.tick(db)
            update.start(conn, None, {"b": {}}, scope="worker")
            assert update.paused(conn, "other")
            command = update.docker_poll(conn, SimpleNamespace(batch="", command_id=""))
            reply = SimpleNamespace(batch=server["batch"], command_id=command["command_id"],
                                    report="prepared", target="a" * 40, error="")
            update.docker_poll(conn, reply)
            coordinator.tick(db)
            coordinator.tick(db)
            reply.command_id = update.read(conn)["docker_command_id"]
            reply.report = "deployed"
            update.docker_poll(conn, reply)
            update.Coordinator().tick(db)
            state = update.read(conn)
            assert state["phase"] == "complete" and state["workers"]["a"]["batch"] == first
            assert not update.paused(conn, "other") and update.paused(conn, "b")
            report = SimpleNamespace(batch="", report="", error="", boot="first", version="")
            assert update.worker_poll(conn, "b", report)["action"] == "prepare"
            assert update.read(conn)["workers"]["a"]["status"] == "等待"


def test_upgrade_recovers_old_worker_version_failure_after_reconnect(tmp_path, monkeypatch):
    """沿用老库中的启动标识，已重启的机器不必为了清除历史版本报错再安装一次。"""
    monkeypatch.setenv("TASKHUB_SEED", "0")
    with TestClient(create_app(db_path=tmp_path / "old.db")) as client:
        db = client.app.state.db
        with db.lock:
            update.save(db.conn, {
                "scope": "worker", "phase": "blocked", "batch": "old", "target": "a" * 40,
                "workers": {"box": {"config": {}, "status": "失败", "apply_sent": True,
                                    "boot": "before", "error": "Worker 重启后的运行版本与目标不一致"}},
            })
            assert update.paused(db.conn, "box")
            report = SimpleNamespace(batch="", report="", error="", boot="after", version="b" * 40)
            assert update.worker_poll(db.conn, "box", report) == {}
            state = update.read(db.conn)
            assert state["phase"] == "complete" and state["workers"]["box"]["status"] == "已更新"
            assert not update.paused(db.conn, "box")


def test_server_failure_and_retry_leave_independent_worker_untouched(tmp_path, monkeypatch):
    """Server 维护失败、重试、取消期间，已发出安装的 Worker 要保持隔离和独立的重试入口。"""
    from taskhub_server.app.routers.managed_update import ServerAction, abort

    monkeypatch.setenv("TASKHUB_SEED", "0")
    with TestClient(create_app(db_path=tmp_path / "retry.db")) as client:
        db = client.app.state.db
        request = SimpleNamespace(app=client.app)
        with db.lock:
            conn = db.conn
            batch = update.start(conn, None, {"box": {}}, scope="worker")["batch"]
            body = SimpleNamespace(batch=batch, report="", error="", boot="before", version="", target="d" * 40)
            update.worker_poll(conn, "box", body)
            body.report = "prepared"
            update.worker_poll(conn, "box", body)
            body.error = "重启权限不足"
            update.worker_poll(conn, "box", body)
            failed = update.read(conn)["workers"]["box"]
            server = update.start(conn, None, {}, mode="docker", scope="server")
            coordinator = update.Coordinator()
            coordinator.tick(db)
            cmd = update.docker_poll(conn, SimpleNamespace(batch="", command_id=""))
            update.docker_poll(conn, SimpleNamespace(batch=server["batch"], command_id=cmd["command_id"],
                                                     error="宿主机预检失败"))
            assert update.read(conn)["phase"] == "blocked"
        action = ServerAction(batch=server["batch"])
        assert retry(request, action)["workers"]["box"] == failed
        assert abort(request, action)["workers"]["box"] == failed
        assert update.paused(conn, "box") and not update.paused(conn, "other")
