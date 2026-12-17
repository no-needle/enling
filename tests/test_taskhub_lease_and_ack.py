"""调度/商品队列：续租、回收与终态 ack 幂等。"""

from datetime import datetime, timedelta, timezone
# time：模拟卡在 I/O 的子进程。
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from common.taskhub.lease import LeaseLost
from scheduler import worker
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
    monkeypatch.setenv("TASKHUB_LEGACY_BASE_URL", "https://gateway.invalid")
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
    assert "default_payload" not in app and data["channel_source"] == "legacy"
    assert data["devices"] == {"enabled": initial_enabled + 3, "online": 2, "busy": 1, "used": 1, "capacity": 5}


def _create_product(client, channel, *, record_id, link_no=""):
    # 走正式入口的数据库锁，避免后台租约维护与测试线程共用一个未提交事务。
    response = client.post("/api/admin/product-tasks", json={
        "channel": channel, "shop": "测试店", "record_id": record_id, "link_no": link_no,
    })
    assert response.status_code == 200, response.text
    return response.json()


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
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"})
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


def test_product_lease_reclaim_and_ack_requires_running(hub):
    client, clock = hub
    created = _create_product(client, "抖音", link_no="L1", record_id="rec-1")

    taken = client.get(
        "/tasks/next",
        params={"channel": "抖音", "shop": "测试店", "consumer": "c1", "timeout": 0},
    ).json()
    assert taken["task_id"] == created["task_id"]
    assert taken["status"] == STATUS_RUNNING
    assert taken["run_id"]
    assert taken["leased_until"]

    # 成功 ack 后再失败 ack，不能覆盖终态。
    ok = client.post(
        "/tasks/ack",
        json={"task_id": taken["task_id"], "ok": True, "run_id": taken["run_id"]},
    ).json()
    assert ok["status"] == STATUS_OK
    late = client.post(
        "/tasks/ack",
        json={
            "task_id": taken["task_id"],
            "ok": False,
            "error": "late fail",
            "run_id": taken["run_id"],
        },
    ).json()
    assert late["status"] == STATUS_OK
    assert late.get("error") in ("", None)


def test_expired_product_running_is_reclaimed(hub):
    client, clock = hub
    _create_product(client, "抖音", link_no="L2", record_id="rec-2")
    taken = client.get(
        "/tasks/next",
        params={"channel": "抖音", "shop": "测试店", "consumer": "c1", "timeout": 0},
    ).json()
    clock[0] += timedelta(seconds=61)
    again = client.get(
        "/tasks/next",
        params={"channel": "抖音", "shop": "测试店", "consumer": "c2", "timeout": 0},
    ).json()
    assert again["task_id"] == taken["task_id"]
    assert again["status"] == STATUS_RUNNING
    assert again["run_id"] != taken["run_id"]

    # 旧 run_id 的 ack 不能结束新领取。
    stale = client.post(
        "/tasks/ack",
        json={
            "task_id": taken["task_id"],
            "ok": False,
            "error": "stale",
            "run_id": taken["run_id"],
        },
    ).json()
    assert stale["status"] == STATUS_RUNNING
    done = client.post(
        "/tasks/ack",
        json={"task_id": again["task_id"], "ok": True, "run_id": again["run_id"]},
    ).json()
    assert done["status"] == STATUS_OK


def test_product_renew_extends_lease(hub):
    client, clock = hub
    _create_product(client, "拼多多", link_no="L3", record_id="rec-3")
    taken = client.get(
        "/tasks/next",
        params={"channel": "拼多多", "shop": "测试店", "consumer": "c1", "timeout": 0},
    ).json()
    first = taken["leased_until"]
    clock[0] += timedelta(seconds=20)
    renewed = client.post(
        "/tasks/renew",
        json={"task_id": taken["task_id"], "run_id": taken["run_id"], "ok": True},
    ).json()
    assert renewed["leased_until"] > first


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
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"}).json()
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
    created = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"}).json()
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


def test_product_worker_cannot_ack_without_its_run_id(hub):
    client, _ = hub
    _create_product(client, "拼多多", record_id="rec-test")
    claim = client.get("/tasks/next", params={
        "channel": "拼多多", "shop": "测试店", "consumer": "box-a", "timeout": 0,
    }).json()
    ack = {"task_id": claim["task_id"], "ok": True}
    assert client.post("/tasks/ack", json=ack).status_code == 409
    assert client.post("/tasks/ack", json={**ack, "run_id": claim["run_id"]}).json()["status"] == STATUS_OK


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
        tid = store.create_dispatch_task(db.conn, job=job)["task_id"]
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
    tid = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"}).json()["task_id"]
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
