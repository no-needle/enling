"""调度/商品队列：续租、回收与终态 ack 幂等。"""

from datetime import datetime, timedelta, timezone
# time：模拟卡在 I/O 的子进程。
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from common.taskhub.lease import LeaseLost
from scheduler import worker
from taskhub_server.app import schedule_util, store, task_logs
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
    assert client.post(f"{endpoint}/run-now").json()["status"] == STATUS_QUEUED
    assert _take_dispatch(client, "box-b").json()["run_id"] != claim["run_id"]


def test_feishu_retry_can_run_alongside_another_device(hub):
    client, _ = hub
    db = client.app.state.db
    with db.lock:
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
