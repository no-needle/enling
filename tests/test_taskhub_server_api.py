# -*- coding: utf-8 -*-
"""taskhub_server：商品 + 调度 next/ack 冒烟（临时 SQLite）。"""

from __future__ import annotations

# pathlib：临时库。
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskhub_server.app.main import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TASKHUB_TOKEN", raising=False)
    monkeypatch.delenv("GATEWAY_TOKEN", raising=False)
    monkeypatch.setenv("TASKHUB_SEED", "0")
    db = tmp_path / "hub.db"
    app = create_app(db_path=db)
    with TestClient(app) as c:
        yield c


def test_health(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_product_next_ack_flow(client: TestClient):
    created = client.post(
        "/api/admin/product-tasks",
        json={
            "channel": "抖音",
            "shop": "店A",
            "link_no": "L1",
            "record_id": "rec1",
        },
    )
    assert created.status_code == 200
    tid = created.json()["task_id"]

    empty = client.get(
        "/tasks/next",
        params={
            "channel": "抖音",
            "shop": "不存在",
            "consumer": "bot",
            "timeout": 0,
        },
    )
    assert empty.status_code == 204

    got = client.get(
        "/tasks/next",
        params={
            "channel": "抖音",
            "shop": "店A",
            "consumer": "bot",
            "timeout": 1,
        },
    )
    assert got.status_code == 200
    body = got.json()
    assert body["task_id"] == tid
    assert body["status"] == "执行中"
    assert body["record_id"] == "rec1"

    ack = client.post("/tasks/ack", json={"task_id": tid, "ok": True})
    assert ack.status_code == 200
    assert ack.json()["status"] == "成功"

    listed = client.get(
        "/task-statuses",
        params={"channel": "抖音", "shop": "店A"},
    )
    assert listed.status_code == 200
    assert any(x["task_id"] == tid for x in listed.json()["items"])


def test_dispatch_next_ack_flow(client: TestClient):
    created = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "assign_device": True,
            "device_id": "waai004",
            "job": "doudian_publish",
            "priority": 3,
            "schedule_type": "immediate",
            "env_packages": ["doudian"],
            "payload": {"mode": "once"},
        },
    )
    assert created.status_code == 200, created.text
    tid = created.json()["task_id"]
    assert created.json()["priority"] == 3

    empty = client.get(
        "/dispatch/next",
        params={"device_id": "other", "timeout": 0},
    )
    assert empty.status_code == 204

    got = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 1},
    )
    assert got.status_code == 200
    body = got.json()
    assert body["task_id"] == tid
    assert body["job"] == "doudian_publish"
    assert body["device_id"] == "waai004"
    assert body["payload"]["mode"] == "once"
    assert body["env_packages"] == ["doudian"]

    ack = client.post(
        "/dispatch/ack",
        json={"task_id": tid, "ok": False, "error": "boom"},
    )
    assert ack.status_code == 200
    assert ack.json()["status"] == "失败"
    assert ack.json()["error"] == "boom"

    stats = client.get("/api/admin/stats")
    assert stats.status_code == 200
    assert stats.json()["dispatch"]["失败"] >= 1


def test_dispatch_priority_and_any_device(client: TestClient):
    low = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "doudian_publish",
            "assign_device": False,
            "priority": 1,
            "payload": {"n": "low"},
        },
    )
    high = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "doudian_publish",
            "assign_device": False,
            "priority": 9,
            "payload": {"n": "high"},
        },
    )
    assert low.status_code == 200 and high.status_code == 200
    got = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 1},
    )
    assert got.status_code == 200
    assert got.json()["payload"]["n"] == "high"
    assert got.json()["device_id"] == "waai004"


def test_dispatch_once_at_promote(client: TestClient):
    from datetime import datetime, timedelta, timezone

    future = (datetime.now(timezone.utc) + timedelta(hours=2)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    created = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "doudian_publish",
            "schedule_type": "once_at",
            "schedule_expr": future,
            "payload": {},
        },
    )
    assert created.status_code == 200
    assert created.json()["status"] == "计划中"
    empty = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 0},
    )
    assert empty.status_code == 204

    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )
    due = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "doudian_publish",
            "schedule_type": "once_at",
            "schedule_expr": past,
            "priority": 1,
            "payload": {"due": True},
        },
    )
    assert due.status_code == 200
    assert due.json()["status"] == "排队中"
    got = client.get(
        "/dispatch/next",
        params={"device_id": "dev1", "timeout": 1},
    )
    assert got.status_code == 200
    assert got.json()["payload"]["due"] is True


def test_admin_jobs(client: TestClient):
    r = client.get("/api/admin/jobs")
    assert r.status_code == 200
    assert "doudian_publish" in r.json()["items"]


def test_single_consumer_and_ack_idempotent(client: TestClient):
    created = client.post(
        "/api/admin/dispatch-tasks",
        json={"job": "doudian_publish", "payload": {"n": 1}, "priority": 1},
    )
    assert created.status_code == 200
    tid = created.json()["task_id"]

    got = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 1},
    )
    assert got.status_code == 200
    assert got.json()["task_id"] == tid
    assert got.json()["consumer"] == "waai004"
    assert got.json()["leased_until"]

    again = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 0},
    )
    assert again.status_code == 204

    ack1 = client.post("/dispatch/ack", json={"task_id": tid, "ok": True})
    assert ack1.status_code == 200
    assert ack1.json()["status"] == "成功"

    ack2 = client.post("/dispatch/ack", json={"task_id": tid, "ok": False, "error": "x"})
    assert ack2.status_code == 200
    # 幂等：保持成功，不被第二次失败覆盖
    assert ack2.json()["status"] == "成功"


def test_lease_reclaim_allows_retake(client: TestClient):
    created = client.post(
        "/api/admin/dispatch-tasks",
        json={"job": "doudian_publish", "payload": {"n": 2}},
    )
    tid = created.json()["task_id"]
    assert (
        client.get(
            "/dispatch/next",
            params={"device_id": "dev-a", "timeout": 1},
        ).status_code
        == 200
    )

    db = client.app.state.db
    with db.lock:
        db.conn.execute(
            """
            UPDATE dispatch_tasks
            SET leased_until = ?
            WHERE task_id = ?
            """,
            ("2000-01-01T00:00:00.000000Z", tid),
        )
        db.conn.commit()
        from taskhub_server.app import store as hub_store

        n = hub_store.reclaim_expired_leases(db.conn)
        db.conn.commit()
    assert n == 1

    retake = client.get(
        "/dispatch/next",
        params={"device_id": "dev-b", "timeout": 1},
    )
    assert retake.status_code == 200
    assert retake.json()["task_id"] == tid
    assert retake.json()["consumer"] == "dev-b"


def test_cron_ack_idempotent_next_run(client: TestClient):
    created = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "doudian_publish",
            "schedule_type": "cron",
            "schedule_expr": "*/5 * * * *",
            "payload": {},
        },
    )
    assert created.status_code == 200
    tid = created.json()["task_id"]
    assert created.json()["status"] == "计划中"

    db = client.app.state.db
    with db.lock:
        db.conn.execute(
            """
            UPDATE dispatch_tasks
            SET status = '排队中', next_run_at = ?
            WHERE task_id = ?
            """,
            ("2000-01-01T00:00:00.000000Z", tid),
        )
        db.conn.commit()

    assert (
        client.get(
            "/dispatch/next",
            params={"device_id": "waai004", "timeout": 1},
        ).status_code
        == 200
    )
    first = client.post("/dispatch/ack", json={"task_id": tid, "ok": True})
    assert first.json()["status"] == "计划中"
    nxt = first.json()["next_run_at"]
    second = client.post("/dispatch/ack", json={"task_id": tid, "ok": True})
    assert second.json()["status"] == "计划中"
    assert second.json()["next_run_at"] == nxt


def test_dispatch_run_now(client: TestClient):
    """计划中任务可立即晋级为排队中，供设备领取。"""
    created = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "doudian_publish",
            "schedule_type": "once_at",
            "schedule_expr": "2099-01-01T00:00:00Z",
            "payload": {"x": 1},
        },
    )
    assert created.status_code == 200, created.text
    tid = created.json()["task_id"]
    assert created.json()["status"] == "计划中"

    # 未到期前不应被领取
    empty = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 1},
    )
    assert empty.status_code == 204

    now = client.post(f"/api/admin/dispatch-tasks/{tid}/run-now")
    assert now.status_code == 200, now.text
    assert now.json()["status"] == "排队中"

    taken = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 1},
    )
    assert taken.status_code == 200
    assert taken.json()["task_id"] == tid

    # 执行中不可立即执行
    bad = client.post(f"/api/admin/dispatch-tasks/{tid}/run-now")
    assert bad.status_code == 400


def test_dispatch_search_pause_batch_delete(client: TestClient):

    a = client.post(
        "/api/admin/dispatch-tasks",
        json={"job": "doudian_publish", "priority": 1, "payload": {"k": "a"}},
    )
    b = client.post(
        "/api/admin/dispatch-tasks",
        json={"job": "doudian_publish", "priority": 2, "payload": {"k": "b"}},
    )
    assert a.status_code == 200 and b.status_code == 200
    tid_a, tid_b = a.json()["task_id"], b.json()["task_id"]

    found = client.get("/api/admin/dispatch-tasks", params={"q": tid_a[:8]})
    assert found.status_code == 200
    assert any(x["task_id"] == tid_a for x in found.json()["items"])

    paused = client.post(f"/api/admin/dispatch-tasks/{tid_a}/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "已暂停"

    empty = client.get(
        "/dispatch/next",
        params={"device_id": "waai004", "timeout": 0},
    )
    # tid_a paused; tid_b still queued — may take b
    if empty.status_code == 200:
        assert empty.json()["task_id"] != tid_a

    batch = client.post(
        "/api/admin/dispatch-tasks/batch",
        json={"action": "resume", "task_ids": [tid_a]},
    )
    assert batch.status_code == 200
    assert batch.json()["ok_count"] >= 1

    deleted = client.post(
        "/api/admin/dispatch-tasks/batch",
        json={"action": "delete", "task_ids": [tid_a, tid_b]},
    )
    assert deleted.status_code == 200
    assert deleted.json()["ok_count"] >= 1


def test_logs_list_empty_ok(client: TestClient, tmp_path, monkeypatch):
    monkeypatch.setenv("APP_LOG_DIR", str(tmp_path / "logs"))
    (tmp_path / "logs" / "doudian_publish").mkdir(parents=True)
    logf = tmp_path / "logs" / "doudian_publish" / "demo.log"
    logf.write_text("hello line1\nhello line2\n", encoding="utf-8")

    apps = client.get("/api/admin/logs/apps")
    assert apps.status_code == 200
    assert "doudian_publish" in apps.json()["items"]

    files = client.get("/api/admin/logs", params={"app": "doudian_publish"})
    assert files.status_code == 200
    assert any(f["name"] == "demo.log" for f in files.json()["items"])

    body = client.get(
        "/api/admin/logs/content",
        params={"app": "doudian_publish", "file": "demo.log"},
    )
    assert body.status_code == 200
    assert "hello line2" in body.json()["content"]


def test_device_and_rpa_heartbeat(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_HEARTBEAT_TIMEOUT_SEC", "120")
    # 未知设备心跳会自动登记
    d = client.post(
        "/api/heartbeat/device",
        json={"device_id": "hb-box-1", "meta": {"host": "pc1"}},
    )
    assert d.status_code == 200, d.text
    assert d.json()["device_online"] is True
    assert d.json()["rpa_online"] is False

    r = client.post(
        "/api/heartbeat/rpa",
        json={
            "device_id": "hb-box-1",
            "service": "scheduler",
            "meta": {"pid": 1},
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["rpa_online"] is True
    assert r.json()["rpa_service"] == "scheduler"

    listed = client.get("/api/admin/devices")
    item = next(x for x in listed.json()["items"] if x["device_id"] == "hb-box-1")
    assert item["device_online"] is True
    assert item["rpa_online"] is True


def test_devices_shops_accounts_and_dispatch_shop(client: TestClient):

    dev = client.post(
        "/api/admin/devices",
        json={"device_id": "box-01", "display_name": "盒子1"},
    )
    assert dev.status_code == 200, dev.text

    shop = client.post(
        "/api/admin/shops",
        json={
            "shop_key": "shop-a",
            "name": "哇爱旗舰店",
            "channel": "抖音",
            "platform": "doudian",
        },
    )
    assert shop.status_code == 200, shop.text
    acc = client.post(
        "/api/admin/shops/shop-a/accounts",
        json={"account_name": "运营A", "login_id": "13800000000"},
    )
    assert acc.status_code == 200, acc.text

    task = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "doudian_publish",
            "shop_key": "shop-a",
            "account_name": "运营A",
            "assign_device": True,
            "device_id": "box-01",
            "payload": {"mode": "once"},
        },
    )
    assert task.status_code == 200, task.text
    body = task.json()
    assert body["shop_key"] == "shop-a"
    assert body["account_name"] == "运营A"
    assert body["payload"]["销售店铺"] == "哇爱旗舰店"
    assert body["payload"]["销售渠道"] == "抖音"
    assert body["payload"]["子账号"] == "运营A"

    shops = client.get("/api/admin/shops")
    assert any(s["shop_key"] == "shop-a" for s in shops.json()["items"])
    assert any(
        a["account_name"] == "运营A"
        for s in shops.json()["items"]
        if s["shop_key"] == "shop-a"
        for a in s["accounts"]
    )


def test_apps_crud_and_required_for_dispatch(client: TestClient):

    listed = client.get("/api/admin/apps")
    assert listed.status_code == 200
    assert any(a["job_name"] == "doudian_publish" for a in listed.json()["items"])

    created = client.post(
        "/api/admin/apps",
        json={
            "job_name": "demo_job",
            "display_name": "演示",
            "env_packages": ["demo"],
            "default_payload": {"mode": "once"},
            "enabled": True,
        },
    )
    assert created.status_code == 200, created.text
    assert created.json()["job_name"] == "demo_job"

    dup = client.post(
        "/api/admin/apps",
        json={"job_name": "demo_job", "display_name": "x"},
    )
    assert dup.status_code == 400

    task = client.post(
        "/api/admin/dispatch-tasks",
        json={"job": "demo_job", "payload": {"x": 1}, "priority": 2},
    )
    assert task.status_code == 200
    assert task.json()["job"] == "demo_job"
    assert task.json()["env_packages"] == ["demo"]

    bad = client.post(
        "/api/admin/dispatch-tasks",
        json={"job": "not_registered", "payload": {}},
    )
    assert bad.status_code == 400


def test_auth_required(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_TOKEN", "secret")
    monkeypatch.setenv("TASKHUB_SEED", "0")
    app = create_app(db_path=tmp_path / "auth.db")
    with TestClient(app) as c:
        bad = c.get("/api/admin/stats")
        assert bad.status_code == 401
        ok = c.get("/api/admin/stats", headers={"X-Auth-Token": "secret"})
        assert ok.status_code == 200
