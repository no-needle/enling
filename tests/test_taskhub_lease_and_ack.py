"""设备调度：续租、回收与终态 ack 幂等。"""

from datetime import datetime, timedelta, timezone
# time：模拟卡在 I/O 的子进程。
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from taskhub_gateway.lease import LeaseLost
from scheduler import worker
from taskhub_contracts.publishing import PUBLISH_FLOWS  # 只有声明试跑的任务才能验证自动重试。
from taskhub_server.app import catalog, schedule_util, store, task_logs
from taskhub_server.app.db import STATUS_FAIL, STATUS_OK, STATUS_QUEUED, STATUS_RUNNING
from taskhub_server.app.main import create_app


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_LEASE_SECONDS", "60")
    monkeypatch.delenv("TASKHUB_TOKEN", raising=False)
    monkeypatch.delenv("GATEWAY_TOKEN", raising=False)
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    clock = [datetime(2030, 1, 1, tzinfo=timezone.utc)]
    monkeypatch.setattr(store, "_now", lambda: schedule_util.format_iso(clock[0]))
    monkeypatch.setattr(store, "utc_now", lambda: clock[0])
    monkeypatch.setattr(schedule_util, "utc_now", lambda: clock[0])
    with TestClient(create_app(db_path=tmp_path / "hub.sqlite")) as client:
        yield client, clock


def test_retired_routes_and_history(hub):
    """退役后历史数据仍可迁移，定时回收不能重置旧记录。"""
    client, _ = hub
    paths = client.app.openapi()["paths"]
    assert "/dispatch/next" in paths
    assert not any(path.startswith(("/tasks/", "/task-status")) or
                   "product-tasks" in path or "queue-mode" in path for path in paths)
    db = client.app.state.db
    with db.lock:
        db.conn.execute(
            "INSERT INTO product_tasks(task_id, channel, shop, status, created_at, updated_at) "
            "VALUES ('history', '渠道', '店铺', ?, '', '')", (STATUS_RUNNING,),
        )
        db.conn.commit()
        store.maintenance_dispatch(db.conn)
        assert db.conn.execute("SELECT status FROM product_tasks WHERE task_id='history'").fetchone()[0] == STATUS_RUNNING


def test_payload_summary_and_env_loading(monkeypatch):
    """摘要不展开嵌套标识，单包字符串和包列表都复用相同的配置入口。"""
    from taskhub_core import envload, runlog

    summary = runlog.summarize_payload({"record_id": "private-id", "mode": {"token": "private-token"}})
    assert "private" not in summary
    monkeypatch.setattr(envload, "load_envs", lambda *args: list(args))
    assert envload.load_envs_for_job("demo") == ["demo"]
    assert envload.load_envs_for_job(["a", "b"]) == ["a", "b"]


def _take_dispatch(client, device="box-a"):
    return client.get("/dispatch/next", params={"device_id": device, "timeout": 0})


def test_dispatch_repeated_filters_and_paging(hub):
    """一个条件内取并集，应用、设备、状态和关键词之间取交集，分页不改变总数。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        for job, devices in [("alpha", ["d1", "d3"]), ("beta", ["d2"]), ("beta", ["d4"]), ("gamma", ["d1"])]:
            store.create_dispatch_task(db.conn, job=job, device_ids=devices, payload={"source": {"record_id": "recTest"}})
        db.conn.commit()
    running = _take_dispatch(client, "d1").json()
    url = "/api/admin/dispatch-tasks"
    client.post(f"{url}/{running['task_id']}/cancel")
    params = {"job": ["alpha", "beta"], "device_id": ["d2", "d3"], "status": ["取消中", "排队中"],
              "q": "recTest", "limit": 1}
    first = client.get(url, params=params).json()
    last = client.get(url, params={**params, "offset": 1}).json()
    assert first["total"] == last["total"] == 2
    assert first["has_more"] and not last["has_more"]
    assert [page["items"][0]["status"] for page in (first, last)] == ["排队中", "取消中"]
    assert client.get(url, params={**params, "status": "执行中"}).json()["total"] == 0
    assert client.get(url, params={"job": ["", "beta", "beta"]}).json()["total"] == 2


def test_overview_distinguishes_attempts_from_current_tasks(hub, monkeypatch):
    """同一个任务两次完成计入两次趋势，当前队列只计一行，未结束的任务仍占名额。"""
    client, clock = hub
    db = client.app.state.db
    with db.lock:
        store.create_app(db.conn, job_name="overview_test", max_concurrency=3)
        # 初始化会登记示例设备，用初始数量作基准，避免把示例设备算作本用例新增的节点。
        initial_enabled = len(catalog.list_devices(db.conn, enabled_only=True))
        # 在线但被停用的设备与没有心跳的设备都不能贡献可用的并发名额。
        catalog.create_device(db.conn, device_id="box-a", max_concurrency=2)
        catalog.create_device(db.conn, device_id="offline")
        catalog.create_device(db.conn, device_id="disabled", enabled=False)
        for device in ("box-a", "idle", "disabled"):
            catalog.heartbeat_device(db.conn, device)
        for _ in range(2):
            store.create_dispatch_task(db.conn, job="overview_test")
        db.conn.commit()
    task = _take_dispatch(client).json()
    client.post("/api/admin/dispatch-tasks/" + task["task_id"] + "/cancel")
    with db.lock:
        now = clock[0].timestamp()
        for i, (seconds, status) in enumerate([(3600, "失败"), (3601, "成功"), (86400, "成功")]):
            db.conn.execute(
                "INSERT INTO dispatch_log_runs(id, task_id, started_at, finished_at, status) VALUES (?, ?, ?, ?, ?)",
                (f"old-{i}", task["task_id"], now-seconds-10, now-seconds, status),
            )
        db.conn.commit()
    data = client.get("/api/admin/stats").json()
    assert data["dispatch"]["total"] == 2 and data["dispatch"]["执行中"] == 0
    assert data["dispatch"]["取消中"] == 1 and data["dispatch"]["排队中"] == 1
    assert len(data["hourly"]) == 24
    assert data["hourly"][-2]["failed"] == data["hourly"][-3]["succeeded"] == 1
    assert sum(item["succeeded"] for item in data["hourly"]) == 1
    app = next(item for item in data["applications"] if item["job"] == "overview_test")
    assert (app["running"], app["queued"], app["limit"]) == (1, 1, 3)
    assert "default_payload" not in app and "channel_source" not in data
    assert data["devices"] == {"enabled": initial_enabled + 3, "online": 2, "busy": 1, "used": 1, "capacity": 5}




def _blocked_job_child(*args):
    time.sleep(60)


def test_worker_stops_blocked_job_process_on_cancel(monkeypatch):
    monkeypatch.setattr(worker, "_execute_job_child", _blocked_job_child)
    checks = iter((None, LeaseLost("cancel")))

    def renew():
        error = next(checks)
        if error:
            raise error

    hub = SimpleNamespace(base_url="http://127.0.0.1:8088", token="")
    start = time.monotonic()
    with pytest.raises(LeaseLost, match="cancel"):
        worker._run_isolated_job(hub, "test", {}, "task", "run", None, renew)
    assert time.monotonic() - start < 15


def test_cancel_holds_task_until_worker_acknowledges_exit(hub):
    client, _ = hub
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish", "payload": PUBLISH_FLOWS["doudian_publish"]["trial"]})
    task_id = created.json()["task_id"]
    claim = _take_dispatch(client).json()
    endpoint = f"/api/admin/dispatch-tasks/{task_id}"
    assert client.post(f"{endpoint}/cancel").json()["status"] == "取消中"
    assert client.post(f"{endpoint}/run-now").status_code == 400
    assert _take_dispatch(client, "box-b").status_code == 204

    ack = client.post("/dispatch/ack", json={
        "task_id": task_id, "run_id": claim["run_id"], "ok": True,
    })
    assert ack.json()["status"] == STATUS_FAIL
    # 失败后仍能按实际设备找到任务，重新执行不应绑定到上一台机器。
    listing = client.get("/api/admin/dispatch-tasks", params={"device_id": "box-a"}).json()
    assert listing["total"] == 1 and listing["items"][0]["executed_device_id"] == "box-a"
    assert not listing["items"][0]["device_ids"]
    assert client.post(f"{endpoint}/run-now").json()["status"] == STATUS_QUEUED
    assert _take_dispatch(client, "box-b").json()["run_id"] != claim["run_id"]
    assert client.get("/api/admin/dispatch-tasks").json()["items"][0]["executed_device_id"] == "box-b"


def test_feishu_retry_can_run_alongside_another_device(hub):
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        # 一台正在查询时，另一台重试需要第二个全局名额。
        store.update_app(db.conn, "feishu_prepare_product", max_concurrency=2)
        first = store.create_dispatch_task(
            db.conn, job="feishu_prepare_product", device_id="box-a",
        )
        second = store.create_dispatch_task(
            db.conn, job="feishu_prepare_product", device_id="box-b",
        )
        db.conn.commit()

    failed_run = _take_dispatch(client, "box-b").json()
    assert failed_run["task_id"] == second["task_id"]
    failed = client.post("/dispatch/ack", json={
        "task_id": failed_run["task_id"],
        "run_id": failed_run["run_id"],
        "ok": False,
        "error": "飞书查询失败",
    })
    assert failed.json()["status"] == STATUS_FAIL

    first_run = _take_dispatch(client, "box-a").json()
    assert first_run["task_id"] == first["task_id"]
    queued = client.post(f"/api/admin/dispatch-tasks/{second['task_id']}/run-now")
    assert queued.json()["status"] == STATUS_QUEUED
    retry = _take_dispatch(client, "box-b").json()
    assert retry["task_id"] == second["task_id"]
    assert retry["status"] == STATUS_RUNNING
    assert retry["run_id"] != failed_run["run_id"]
    assert _take_dispatch(client, "box-b").status_code == 204


def test_dispatch_pagination_counts_only_matching_tasks(hub):
    client, _ = hub
    endpoint = "/api/admin/dispatch-tasks"
    matching_ids = []
    for device in ("box-a", "box-b", "box-a"):
        response = client.post(endpoint, json={
            "job": "doudian_publish", "device_id": device, "assign_device": True,
        })
        assert response.status_code == 200, response.text
        if device == "box-a":
            matching_ids.append(response.json()["task_id"])

    filters = {"device_id": "box-a", "status": STATUS_QUEUED, "job": "doudian_publish"}
    for offset, expected_id in enumerate(reversed(matching_ids)):
        response = client.get(endpoint, params={**filters, "limit": 1, "offset": offset})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["total"] == 2
        assert result["has_more"] == (offset == 0)
        assert [task["task_id"] for task in result["items"]] == [expected_id]

    last = client.get(endpoint, params={**filters, "limit": 1, "offset": 4}).json()
    assert last == {"items": [], "total": 2, "has_more": False}
    empty = client.get(endpoint, params={**filters, "q": "no-such-task"}).json()
    assert empty == {"items": [], "total": 0, "has_more": False}


def test_dispatch_renew_keeps_same_run_from_reclaim(hub):
    client, clock = hub
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"})
    assert created.status_code == 200, created.text
    claim = _take_dispatch(client).json()
    first_until = claim["leased_until"]

    clock[0] += timedelta(seconds=30)
    renewed = client.post(
        "/dispatch/renew",
        json={"task_id": claim["task_id"], "run_id": claim["run_id"]},
    ).json()
    assert renewed["status"] == STATUS_RUNNING
    assert renewed["leased_until"] > first_until

    # 若没有续租，这里已经超过原租约；续租后不应被回收。
    clock[0] += timedelta(seconds=40)
    assert _take_dispatch(client, "box-b").status_code == 204
    ack = client.post(
        "/dispatch/ack",
        json={
            "task_id": claim["task_id"],
            "ok": True,
            "run_id": claim["run_id"],
            "leased_until": claim["leased_until"],
        },
    ).json()
    assert ack["status"] == STATUS_OK








def test_dispatch_rejects_missing_ack_and_expired_owner(hub):
    client, clock = hub
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"}).json()
    claim = _take_dispatch(client).json()
    assert claim["task_id"] == created["task_id"]

    ack = {"task_id": claim["task_id"], "ok": True}
    assert client.post("/dispatch/ack", json=ack).json()["status"] == STATUS_RUNNING
    ack["run_id"] = claim["run_id"]
    clock[0] += timedelta(seconds=61)
    assert client.post("/dispatch/renew", json=ack).json()["renewed"] is False
    assert client.post("/dispatch/ack", json=ack).json()["status"] != STATUS_OK


def test_dispatch_reclaims_running_with_empty_leased_until(hub):
    """无租约的幽灵「执行中」须能按 updated_at 兜底回收，否则设备看似永久占用。"""
    client, clock = hub
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish", "payload": PUBLISH_FLOWS["doudian_publish"]["trial"]}).json()
    claim = _take_dispatch(client).json()
    task_id = claim["task_id"]
    db = client.app.state.db
    with db.lock:
        db.conn.execute(
            "UPDATE dispatch_tasks SET leased_until = NULL, updated_at = ? WHERE task_id = ?",
            (store._now(), task_id),
        )
        db.conn.commit()

    clock[0] += timedelta(seconds=61)
    again = _take_dispatch(client, "box-b")
    assert again.status_code == 200
    body = again.json()
    assert body["task_id"] == created["task_id"]
    assert body["status"] == STATUS_RUNNING
    assert body["run_id"] != claim["run_id"]
    assert body["consumer"] == "box-b"


def test_dispatch_max_run_refuses_renew_and_force_reclaims(hub, monkeypatch):
    """超最长执行时长后：拒续租；租约仍有效时也必须立刻回收，任务与执行记录一致收尾。"""
    monkeypatch.setenv("TASKHUB_MAX_RUN_SECONDS", "120")
    client, clock = hub
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish", "payload": PUBLISH_FLOWS["doudian_publish"]["trial"]}).json()
    claim = _take_dispatch(client).json()
    assert claim["task_id"] == created["task_id"]

    # 第 90 秒续租到第 150 秒，确保越过执行上限时普通租约仍有效。
    for _ in range(3):
        clock[0] += timedelta(seconds=30)
        still = client.post(
            "/dispatch/renew",
            json={"task_id": claim["task_id"], "run_id": claim["run_id"]},
        ).json()
        assert still.get("renewed") is True

    clock[0] += timedelta(seconds=31)
    assert still["leased_until"] > store._now()
    refused = client.post(
        "/dispatch/renew",
        json={"task_id": claim["task_id"], "run_id": claim["run_id"]},
    ).json()
    assert refused.get("renewed") is False

    # 验收关键路径：租约未到期时 reclaim 必须 >0，且状态与日志一起收尾。
    db = client.app.state.db
    with db.lock:
        before = store.get_dispatch_by_id(db.conn, claim["task_id"])
        assert before["status"] == STATUS_RUNNING
        assert before["leased_until"] > store._now()
        reclaimed = store.reclaim_expired_leases(db.conn)
        db.conn.commit()
        after = store.get_dispatch_by_id(db.conn, claim["task_id"])
        old_run = db.conn.execute(
            "SELECT status, finished_at FROM dispatch_log_runs WHERE id=?",
            (claim["run_id"],),
        ).fetchone()
    assert reclaimed == 1
    assert after["status"] == STATUS_QUEUED
    assert not after.get("leased_until")
    assert after.get("consumer") in ("", None)
    assert old_run["status"] == "超时"
    assert old_run["finished_at"] is not None

    again = _take_dispatch(client, "box-b")
    assert again.status_code == 200
    body = again.json()
    assert body["task_id"] == created["task_id"]
    assert body["run_id"] != claim["run_id"]
    assert body["consumer"] == "box-b"




def test_device_app_limits_and_publish_exclusion(hub):
    """同设备跳过已满的应用，所有设备共享额度，降额不强杀在途任务。"""
    client, _ = hub
    db = client.app.state.db
    prep = "feishu_prepare_product"
    with db.lock:
        assert store.update_app(db.conn, job_name=prep, max_concurrency=2)["max_concurrency"] == 2
        for job in [prep, prep, prep, "doudian_publish", "tmall_publish", "pdd_publish"]:
            store.create_dispatch_task(db.conn, job=job)
        db.conn.commit()
    assert [_take_dispatch(client).json()["job"] for _ in range(3)] == [prep, prep, "doudian_publish"]
    assert _take_dispatch(client).status_code == 204
    assert _take_dispatch(client, "box-b").json()["job"] == "tmall_publish"
    with db.lock:
        store.update_app(db.conn, prep, max_concurrency=1)
        store.create_dispatch_task(db.conn, job=prep)
        db.conn.commit()
    assert _take_dispatch(client).status_code == 204
    assert _take_dispatch(client, "box-b").status_code == 204
    assert _take_dispatch(client, "box-c").json()["job"] == "pdd_publish"

def test_app_capacity_api(hub):
    """网页新建、编辑和局部更新都能保留应用全局上限。"""
    client, _ = hub
    url = "/api/admin/apps"
    body = {"job_name": "test_parallel", "max_concurrency": 30}
    assert client.post(url, json=body).json()["max_concurrency"] == 30
    path = url + "/test_parallel"
    assert client.put(path, json={"max_concurrency": 100}).json()["max_concurrency"] == 100
    # SQLite 的有符号整数无法保存 2**63。错误请求应当被拒绝，且不改动之前的并发配置。
    for bad in (0, -1, 1.5, True, "9", 2**63):
        assert client.post(url, json={"job_name": "invalid_limit", "max_concurrency": bad}).status_code == 422
        assert client.put(path, json={"max_concurrency": bad}).status_code == 422
    assert client.put(path, json={"description": "测试"}).json()["max_concurrency"] == 100
    assert client.put(url + "/doudian_publish", json={"max_concurrency": 3}).json()["max_concurrency"] == 3


@pytest.mark.parametrize("completed", [True, False])
@pytest.mark.parametrize("job", ["doudian_publish", "tmall_publish", "pdd_publish", "ordinary"])
def test_restart_waits_for_owner_and_never_replays_success(hub, completed, job):
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        tid = store.create_dispatch_task(db.conn, job=job, payload=PUBLISH_FLOWS[job]["trial"] if job in PUBLISH_FLOWS else {})["task_id"]
        db.conn.commit()
    claim = _take_dispatch(client).json()
    request = {"task_id": tid, "run_id": claim["run_id"]}
    url = f"/api/admin/dispatch-tasks/{tid}"
    assert client.post(url + "/requeue").json()["status"] == "重启中"
    assert not client.post("/dispatch/renew", json=request).json()["renewed"]
    assert _take_dispatch(client, "box-b").status_code == 204
    assert client.post("/dispatch/ack", json={**request, "ok": False, "run_id": "old"}).json()["status"] == "重启中"
    assert _take_dispatch(client).status_code == 204
    result = client.post("/dispatch/ack", json={**request, "ok": completed}).json()
    if not completed and job != "ordinary":
        assert result["status"] == STATUS_FAIL and "待核验" in result["error"]
        assert _take_dispatch(client).status_code == 204
        return
    assert result["status"] == (STATUS_OK if completed else STATUS_QUEUED)
    if completed:
        assert _take_dispatch(client).status_code == 204
    else:
        assert _take_dispatch(client).json()["run_id"] != claim["run_id"]


def test_reserved_browser_slot(hub):
    client, _ = hub
    client.post("/api/admin/devices", json={"device_id": "box-a", "max_concurrency": 9})
    db = client.app.state.db
    with db.lock:
        for index in range(9):
            store.create_dispatch_task(db.conn, job=f"ordinary_{index}")
        store.create_dispatch_task(db.conn, job="tmall_publish")
        db.conn.commit()
    for index in range(8):
        assert _take_dispatch(client).json()["job"] == f"ordinary_{index}"
    assert _take_dispatch(client).json()["job"] == "tmall_publish"
    assert _take_dispatch(client).status_code == 204
    assert _take_dispatch(client, "box-b").json()["job"] == "ordinary_8"


def test_restart_without_owner_confirmation_requires_review(hub):
    client, clock = hub
    tid = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish", "payload": PUBLISH_FLOWS["doudian_publish"]["trial"]}).json()["task_id"]
    _take_dispatch(client)
    path = f"/api/admin/dispatch-tasks/{tid}"
    assert client.post(path + "/requeue").json()["status"] == "重启中"
    assert client.delete(path).status_code == 409
    clock[0] += timedelta(seconds=61)
    assert _take_dispatch(client).status_code == 204
    stopped = client.get(path).json()
    assert stopped["status"] == STATUS_FAIL and "未获设备确认" in stopped["error"]


def test_manual_priority_and_queue_diagnostics(hub):
    """手动优先只生效一次，不能抢占正在执行的浏览器或突破设备限制。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        first = store.create_dispatch_task(db.conn, job="tmall_publish", priority=99, device_id="box-a")
        second = store.create_dispatch_task(db.conn, job="doudian_publish", priority=2, device_id="box-a")
        db.conn.commit()
    url = "/api/admin/dispatch-tasks/"
    assert client.post(url + second["task_id"] + "/run-now").json()["priority"] == 2
    assert _take_dispatch(client, "box-b").status_code == 204
    assert _take_dispatch(client).json()["task_id"] == second["task_id"]
    assert _take_dispatch(client).status_code == 204
    info = client.get(url + first["task_id"] + "/queue-info").json()
    assert "浏览器" in info["devices"][0]["reason"]
    assert second["task_id"] in info["devices"][0]["running"]
    with db.lock:
        assert not db.conn.execute("SELECT manual_run FROM dispatch_tasks WHERE task_id=?", (second["task_id"],)).fetchone()[0]


def test_batch_run_skips_unconfigured_copy(hub):
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        copy = store.create_dispatch_task(db.conn, job="legacy_channel_copy")["task_id"]
        store.pause_dispatch(db.conn, copy)
        normal = store.create_dispatch_task(db.conn, job="tmall_publish")["task_id"]
        db.conn.commit()
    result = client.post("/api/admin/dispatch-tasks/batch", json={
        "action": "run_now", "task_ids": [copy, normal],
    }).json()
    assert result["fail_ids"] == [copy] and result["ok_ids"] == [normal]
    assert _take_dispatch(client).json()["task_id"] == normal
    assert _take_dispatch(client).status_code == 204

def test_device_capacity_across_jobs(hub):
    client, _ = hub
    url = "/api/admin/devices"
    assert client.post(url, json={"device_id": "box-a", "display_name": "测试"}).json()["max_concurrency"] == 3
    path = url + "/box-a"
    for bad in (0, 10, True):
        assert client.put(path, json={"max_concurrency": bad}).status_code == 422
    db = client.app.state.db
    with db.lock:
        for job in ("demo_a", "demo_b", "tmall_publish", "demo_c"):
            store.create_dispatch_task(db.conn, job=job)
        db.conn.commit()
    for _ in range(3):
        assert _take_dispatch(client).status_code == 200
    assert _take_dispatch(client).status_code == 204
    assert client.put(path, json={"max_concurrency": 1}).json()["max_concurrency"] == 1
    assert _take_dispatch(client).status_code == 204
    row = client.get(url).json()["items"][0]
    assert row["active_count"] == len(row["running_tasks"]) == 3
    client.put(path, json={"max_concurrency": 4})
    assert _take_dispatch(client).status_code == 200

@pytest.mark.parametrize("owners", [("a", "a", "a"), ("a", "b", "c"), ("a", "b", "c") * 3])
def test_global_capacity_release(hub, owners):
    """三台设备各领三单能突破旧的八单限制，达到配置值后空闲设备仍要等待名额释放。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        store.create_app(db.conn, job_name="shared_query", max_concurrency=len(owners))
        for _ in range(len(owners) + 1):
            store.create_dispatch_task(db.conn, job="shared_query")
        db.conn.commit()
    claims = [_take_dispatch(client, device).json() for device in owners]
    assert len({claim["task_id"] for claim in claims}) == len(owners)
    assert _take_dispatch(client, "d").status_code == 204
    first = claims[0]
    with db.lock:
        store.ack_dispatch_task(db.conn, first["task_id"], ok=True, run_id=first["run_id"],
                                leased_until=first["leased_until"], result={})
    assert _take_dispatch(client, "d").json()["job"] == "shared_query"


def test_queue_diagnostics_for_missing_runtime_configuration(hub):
    """同一设备区分尚未安装和配置缺失。诊断应与领单过滤一致，不需要获取变量值。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_device(db.conn, device_id="policy-box")
        task = store.create_dispatch_task(db.conn, job="demo_policy", device_id="policy-box")
        db.conn.commit()
    url = f"/api/admin/dispatch-tasks/{task['task_id']}/queue-info"
    for missing, reason in ((["demo_policy"], "运行配置未就绪"), ([], "未提供该应用")):
        with db.lock:
            catalog.heartbeat_rpa(db.conn, "policy-box", meta={"installed_jobs": [], "unready_jobs": missing})
            db.conn.commit()
        device = client.get(url).json()["devices"][0]
        assert device["free"] == 0 and reason in device["reason"]
        assert _take_dispatch(client, "policy-box").status_code == 204


def test_mysql_claim_gate(monkeypatch):
    """模拟多台设备同时长轮询，验证单连接领单排队和断线退出。"""
    import asyncio  # 在同一事件循环并发发起请求。
    from contextlib import nullcontext  # 不用真实数据库锁，以便检测是否并行进入。
    from unittest.mock import AsyncMock  # 模拟断开连接的请求。
    from taskhub_server.app.routers import dispatch

    state = SimpleNamespace(db=SimpleNamespace(backend="mysql", lock=nullcontext(), conn=None))
    busy = []
    calls = []
    def claim(conn, device_id, *, plugins_only=False):
        busy.append(device_id)
        calls.append(len(busy))
        time.sleep(0.01)
        busy.remove(device_id)
    monkeypatch.setattr(dispatch.managed_update, "paused", lambda *args: False)
    monkeypatch.setattr(store, "take_dispatch_task", claim)

    async def run():
        async def take(i):
            request = SimpleNamespace(app=SimpleNamespace(state=state), is_disconnected=AsyncMock(return_value=i == 0))
            return await dispatch.dispatch_next(request, device_id=str(i), timeout=0)
        responses = await asyncio.gather(*(take(i) for i in range(6)))
        assert all(r.status_code == 204 for r in responses)
    asyncio.run(run())
    assert calls == [1] * 5

@pytest.mark.parametrize("job", sorted(PUBLISH_FLOWS))
def test_formal_publish_cannot_replay_after_lease_loss(hub, job):
    """历史任务可能省略提交开关，必须按正式发布保护，避免设备失联后重复上架。"""
    client, clock = hub
    db = client.app.state.db
    with db.lock:
        tid = store.create_dispatch_task(db.conn, job=job)["task_id"]
        db.conn.commit()
    assert _take_dispatch(client).json()["task_id"] == tid
    path = f"/api/admin/dispatch-tasks/{tid}"
    for action in ("requeue", "run-now"):
        assert client.post(f"{path}/{action}").status_code == 409
    clock[0] += timedelta(seconds=61)
    assert _take_dispatch(client, "box-b").status_code == 204
    task = client.get(path).json()
    assert task["status"] == STATUS_FAIL and "人工核对" in task["error"]
