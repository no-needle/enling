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
    monkeypatch.setenv("TASKHUB_LEGACY_BASE_URL", "")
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


def test_legacy_product_list_passes_filters(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_LEGACY_BASE_URL", "https://legacy.example.com")
    monkeypatch.setenv("TASKHUB_LEGACY_TOKEN", "mock-token")

    class LegacyClient:
        def __init__(self, *, base_url, token, default_timeout):
            assert base_url == "https://legacy.example.com"
            assert token == "mock-token"

        def list_statuses(self, channel, shop, *, status, limit):
            assert (channel, shop, status, limit) == ("抖音", "店A", "超时", 200)
            return [{"task_id": "remote-1", "status": "超时"}]

    monkeypatch.setattr("taskhub_server.app.routers.admin.TaskHubClient", LegacyClient)
    result = client.get("/api/admin/product-tasks", params={
        "channel": "抖音", "shop": "店A", "status": "超时",
    })
    assert result.json() == {"source": "legacy", "items": [{"task_id": "remote-1", "status": "超时"}]}


def test_copy_legacy_product_creates_only_selected_local_tasks(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    from taskhub_server.app import feishu_preparation

    monkeypatch.setattr("taskhub_server.app.main.prepare_next", lambda path: None)
    monkeypatch.setattr(feishu_preparation, "_load_product", lambda source: {
        "记录id": source["record_id"], "上架属性": {"品牌": "示例"}, "规格模板_list": {"颜色": ["红"]},
    })
    class ReadOnlyLegacy:
        def list_statuses(self, channel, shop, *, status, limit):
            assert (channel, shop, status, limit) == ("", "店A", None, 200)
            return [
                {"task_id": "old-1", "channel": "抖音", "shop": "店A", "record_id": "rec1"},
                {"task_id": "old-2", "channel": "抖音", "shop": "店A", "record_id": "rec2"},
                {"task_id": "old-3", "channel": "天猫", "shop": "店A", "status": "处理完成"},
                {"task_id": "old-5", "channel": "拼多多", "shop": "店A", "record_id": "rec5", "status": "异常"},
                {"task_id": "old-4", "channel": "抖音", "shop": "店A", "record_id": "rec4"},
            ]

    monkeypatch.setattr("taskhub_server.app.routers.admin._legacy_product_client", ReadOnlyLegacy)
    shop = client.post("/api/admin/shops", json={
        "shop_key": "copy-shop", "name": "店A", "channel": "抖音", "platform": "doudian",
    })
    assert shop.status_code == 200
    assert client.post("/api/admin/devices", json={"device_id": "copy-box"}).status_code == 200
    account = client.post("/api/admin/shops/copy-shop/accounts", json={
        "account_name": "运营账号", "login_id": "example-login", "login_device_ids": ["copy-box"],
    })
    assert account.status_code == 200
    endpoint = "/api/admin/product-tasks/copy-legacy"
    assert client.post("/api/admin/apps", json={"job_name": "pdd_publish"}).status_code == 200
    body = {"shop": "店A", "task_ids": ["old-1", "old-2", "old-3", "old-5"]}
    assert client.post(endpoint, json=body).json() == {"imported": 4, "skipped": 0, "unsupported": 0}
    assert client.post(endpoint, json=body).json() == {"imported": 0, "skipped": 4, "unsupported": 0}
    tasks = client.get("/api/admin/dispatch-tasks").json()["items"]
    assert len(tasks) == 4
    paused = next(task for task in tasks if task["job"] == "legacy_channel_copy")
    assert paused["status"] == "已暂停"
    assert paused["payload"]["channel_task"]["channel"] == "天猫"
    assert client.post(f'/api/admin/dispatch-tasks/{paused["task_id"]}/run-now').status_code == 409
    pdd = next(task for task in tasks if task["payload"].get("platform") == "pdd")
    assert pdd["payload"]["source"]["record_id"] == "rec5"
    assert client.post(f'/api/admin/dispatch-tasks/{pdd["task_id"]}/pause').status_code == 200
    tasks = [task for task in tasks if task["payload"].get("platform") == "doudian"]
    upstream_ids = {task["task_id"] for task in tasks}
    assert len(tasks) == 2
    for _ in tasks:
        claim = client.get("/dispatch/next", params={"device_id": "prep-box", "timeout": 0}).json()
        product = feishu_preparation._load_product(claim["payload"]["source"])
        acknowledged = client.post("/dispatch/ack", json={
            "task_id": claim["task_id"], "leased_until": claim["leased_until"],
            "result": {"task_param": product},
        })
        assert acknowledged.json()["status"] == "成功"
    tasks = client.get("/api/admin/dispatch-tasks", params={"job": "doudian_publish"}).json()["items"]
    assert {task["payload"]["upstream_task_id"] for task in tasks} == upstream_ids
    assert {task["payload"]["legacy_source_id"] for task in tasks} == {"old-1", "old-2"}
    for task in tasks:
        assert task["shop_key"] == "copy-shop"
        assert task["payload"]["task_id"] == task["task_id"]
        assert task["payload"]["account_name"] == task["account_name"] == "运营账号"
        assert task["payload"]["run_device_id"] == [task["device_id"]] == ["copy-box"]
        assert task["payload"]["shop_info"]["accounts"] == [
            {"account_name": "运营账号", "login_id": "example-login", "phone": "example-login", "password": "", "enabled": True, "login_device_ids": ["copy-box"]},
        ]


def test_dispatch_log_is_scoped_to_task(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APP_LOG_DIR", str(tmp_path))
    task_id = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"}).json()["task_id"]
    endpoint = f"/api/admin/dispatch-tasks/{task_id}/logs"
    assert client.get(endpoint).json()["available"] is False
    folder = tmp_path / "task_runs"
    folder.mkdir()
    (folder / f"{task_id}.log").write_text("本次执行", encoding="utf-8")
    (folder / "another.log").write_text("另一条任务", encoding="utf-8")
    assert client.get(endpoint).json()["content"] == "本次执行"


def test_task_logs_upload_dedupe_and_expire_without_deleting_task(client: TestClient):
    # time 提供实际日志时间；直接回填过期时间模拟跨越 72 小时。
    import time
    from taskhub_server.app import task_logs

    task_id = client.post("/api/admin/dispatch-tasks", json={"job": "doudian_publish"}).json()["task_id"]
    claim = client.get("/dispatch/next", params={"device_id": "worker-a", "timeout": 0}).json()
    run_id = claim["run_id"]
    upload = f"/dispatch/runs/{run_id}/logs"
    read = f"/api/admin/dispatch-tasks/{task_id}/logs"
    initial = client.get(read).json()
    assert initial["run_id"] == run_id
    assert "已领取任务" in initial["content"]
    batch = {"entries": [{"seq": 1, "content": "远端运行记录", "created_at": time.time()}]}
    assert client.post(upload, json=batch).status_code == 200
    assert client.post(upload, json=batch).status_code == 200
    delta = client.get(read, params={"run_id": run_id, "after": initial["cursor"]}).json()
    assert delta["content"] == "远端运行记录"
    result = client.post("/dispatch/ack", json={
        "task_id": task_id, "run_id": run_id, "leased_until": claim["leased_until"],
        "ok": False, "error": "验证失败",
    })
    assert result.json()["status"] == "失败"
    assert "网关：任务失败。验证失败" in client.get(read).json()["content"]
    runs_api = f"/api/admin/dispatch-tasks/{task_id}/runs"
    assert client.post(f"/api/admin/dispatch-tasks/{task_id}/run-now").status_code == 200
    second = client.get("/dispatch/next", params={"device_id": "worker-b", "timeout": 0}).json()
    second_id = second["run_id"]
    assert run_id != second_id
    assert "远端运行记录" not in client.get(read, params={"run_id": second_id}).json()["content"]
    assert "远端运行记录" in client.get(read, params={"run_id": run_id}).json()["content"]
    assert client.get(read, params={"run_id": "unknown-run"}).status_code == 404
    listed = client.get(runs_api, params={"limit": 1}).json()
    assert listed["total"] == 2
    assert listed["items"][0]["id"] == second_id
    assert listed["items"][0]["status"] == "执行中"
    first = client.get(runs_api, params={"limit": 1, "offset": 1}).json()["items"][0]
    assert first["device_id"] == "worker-a"
    assert first["status"] == "失败"
    assert first["finished_at"] >= first["started_at"]

    db = client.app.state.db
    with db.lock, db.conn:
        old = time.time() - 73 * 3600
        db.conn.execute("UPDATE dispatch_log_entries SET created_at=?", (old,))
        db.conn.execute("UPDATE dispatch_log_runs SET started_at=?", (old,))
        task_logs.cleanup(db.conn)
        assert db.conn.execute("SELECT COUNT(*) FROM dispatch_log_entries").fetchone()[0] == 0
        assert db.conn.execute("SELECT COUNT(*) FROM dispatch_log_runs").fetchone()[0] == 2
    assert client.get(read, params={"run_id": run_id}).json()["available"] is False
    assert client.get(runs_api).json()["items"][1]["has_logs"] == 0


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


def test_dispatch_payload_edit_preserves_route_and_locks_after_claim(client: TestClient):
    created = client.post("/api/admin/dispatch-tasks", json={
        "job": "doudian_publish", "assign_device": True, "device_id": "box-a",
        "payload": {"channel_task": {"task_id": "old-1", "record_id": "rec_old"}},
    }).json()
    endpoint = f"/api/admin/dispatch-tasks/{created['task_id']}/payload"
    update = {"payload": {"record_id": "rec_new", "custom": [1]}, "expected_updated_at": created["updated_at"]}
    assert client.put(endpoint, json={"payload": {"custom": [1]}}).status_code == 400
    saved = client.put(endpoint, json=update)
    assert saved.status_code == 200
    assert saved.json()["device_id"] == "box-a"
    assert saved.json()["payload"]["source_task_id"] == "old-1"
    assert saved.json()["payload"]["channel_task"]["record_id"] == "rec_new"
    assert client.put(endpoint, json=update).status_code == 409
    taken = client.get("/dispatch/next", params={"device_id": "box-a", "timeout": 0}).json()
    assert taken["payload"]["task_param"] == update["payload"]
    assert client.put(endpoint, json={"payload": {"record_id": "rec_other"}}).status_code == 409


def test_product_import_moves_only_eligible_tasks_once(client: TestClient):
    source = {"channel": "抖音", "shop": "店A"}
    seed = [
        {**source, "record_id": "rec1", "link_no": "L1"},
        {**source, "record_id": "rec2", "link_no": "L2"},
        {**source, "link_no": "未填记录"},
        {**source, "shop": "店B", "record_id": "rec3"},
    ]
    created = [client.post("/api/admin/product-tasks", json=row).json() for row in seed]
    endpoint = "/api/admin/product-tasks/import"
    assert client.post(endpoint, json=source).json() == {"imported": 2, "skipped": 1}
    assert client.post(endpoint, json=source).json() == {"imported": 0, "skipped": 1}

    # 旧接口按店铺领取时只看见留在渠道队列的商品。
    old = client.get("/tasks/next", params={**source, "timeout": 0})
    assert old.json()["task_id"] == created[2]["task_id"]
    for original in created[:2]:
        taken = client.get("/dispatch/next", params={"device_id": "worker", "timeout": 0})
        assert taken.status_code == 200
        body = taken.json()
        assert body["job"] == "doudian_publish"
        assert body["payload"]["shop"] == source["shop"]
        assert body["payload"]["channel_task"]["task_id"] == original["task_id"]
        assert body["payload"]["channel_task"]["record_id"] == original["record_id"]
        assert body["payload"]["task_param"]["record_id"] == original["record_id"]
        assert body["payload"]["source_task_id"] == original["task_id"]
        assert body["payload"]["task_id"] == body["task_id"]
        assert "run_device_id" not in body["payload"]["task_param"]
    untouched = client.get("/task-statuses", params={**source, "shop": "店B"})
    assert untouched.json()["items"][0]["status"] == "排队中"


def test_product_import_selected_tasks_across_shops(client: TestClient):
    def create(shop, record_id):
        return client.post("/api/admin/product-tasks", json={
            "channel": "抖音", "shop": shop, "record_id": record_id,
        }).json()["task_id"]

    failed = create("店A", "rec1")
    queued = create("店B", "rec2")
    unselected = create("店B", "rec3")
    done = create("店B", "rec4")
    client.post("/tasks/ack", json={"task_id": failed, "ok": False})
    client.post("/tasks/ack", json={"task_id": done, "ok": True})

    endpoint = "/api/admin/product-tasks/import"
    assert client.post(endpoint, json={"task_ids": [failed]}).json() == {"imported": 1, "skipped": 0}
    assert client.post(endpoint, json={"task_ids": [queued, failed, done]}).json() == {
        "imported": 1, "skipped": 2,
    }
    listed = client.get("/api/admin/product-tasks").json()["items"]
    statuses = {row["task_id"]: row["status"] for row in listed}
    assert statuses[unselected] == "排队中"
    assert statuses[done] == "成功"
    entries = client.get("/api/admin/dispatch-tasks").json()["items"]
    assert {row["payload"]["shop"] for row in entries} == {"店A", "店B"}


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


def test_dispatch_prefers_own_device_and_reports_runtime_device(client: TestClient):
    endpoint = "/api/admin/dispatch-tasks"
    shared = client.post(endpoint, json={
        "job": "doudian_publish", "assign_device": False, "priority": 99,
    }).json()
    other = client.post(endpoint, json={
        "job": "doudian_publish", "assign_device": True, "device_id": "box-b",
    }).json()
    own = client.post(endpoint, json={
        "job": "doudian_publish", "assign_device": True, "device_ids": ["box-a", "box-c"],
    }).json()
    assert shared["payload"]["run_device_id"] == []
    assert own["payload"]["run_device_id"] == ["box-a", "box-c"]
    assert client.get(endpoint, params={"device_id": "box-c"}).json()["items"][0]["task_id"] == own["task_id"]
    params = {"device_id": "box-a", "timeout": 0}
    first = client.get("/dispatch/next", params=params).json()
    second = client.get("/dispatch/next", params=params).json()
    assert [first["task_id"], second["task_id"]] == [own["task_id"], shared["task_id"]]
    assert first["payload"]["run_device_id"] == ["box-a", "box-c"]
    assert first["device_id"] == "box-a"
    assert second["payload"]["run_device_id"] == ["box-a"]
    assert client.get("/dispatch/next", params={"device_id": "box-c", "timeout": 0}).status_code == 204
    listed = {row["task_id"]: row for row in client.get(endpoint).json()["items"]}
    assert listed[shared["task_id"]]["payload"]["run_device_id"] == ["box-a"]
    assert listed[other["task_id"]]["status"] == "排队中"


def test_worker_upstream_creates_one_mapped_downstream(client: TestClient):
    endpoint = "/api/admin/dispatch-tasks"
    created = client.post(endpoint, json={
        "job": "doudian_publish",
        "payload": {"mode": "once", "do_submit": False, "force_republish": True},
        "device_ids": ["target"],
        "assign_device": True,
        "upstream": {"job": "doudian_publish", "payload": {"do_submit": False},
                     "result_key": "data", "target_key": "task_param"},
    })
    assert created.status_code == 200
    upstream = created.json()
    assert len(client.get(endpoint).json()["items"]) == 1
    claim = client.get("/dispatch/next", params={"device_id": "worker", "timeout": 0}).json()
    assert claim["task_id"] == upstream["task_id"]
    assert claim["has_downstream"] and "_downstream_config" not in claim["payload"]
    ack = {"task_id": upstream["task_id"], "ok": True, "result": {"data": {"value": 5}}}
    assert client.post("/dispatch/ack", json=ack).json()["status"] == "执行中"
    ack["leased_until"] = claim["leased_until"]
    first = client.post("/dispatch/ack", json=ack).json()
    repeat = client.post("/dispatch/ack", json=ack).json()
    assert first["status"] == "成功"
    assert first["payload"]["downstream_task_id"] == repeat["payload"]["downstream_task_id"]
    downstream = client.get("/dispatch/next", params={"device_id": "target", "timeout": 0}).json()
    assert downstream["payload"]["task_param"] == {"value": 5}
    assert downstream["payload"]["upstream_task_id"] == upstream["task_id"]
    # 下游不继承模板里的试跑/重上架开关，缺省走正式提交。
    assert "do_submit" not in downstream["payload"]
    assert "force_republish" not in downstream["payload"]
    assert len(client.get(endpoint).json()["items"]) == 2
    restart = f"{endpoint}/{upstream['task_id']}/requeue"
    assert client.post(restart).status_code == 409
    assert client.delete(f"{endpoint}/{downstream['task_id']}").status_code == 200
    resumed = client.post(restart).json()
    assert resumed["status"] == "排队中"
    assert "downstream_task_id" not in resumed["payload"]


@pytest.mark.parametrize("prepare_feishu", [False, True])
def test_cron_upstream_creates_one_immediate_downstream_per_run(client: TestClient, prepare_feishu: bool):
    endpoint = "/api/admin/dispatch-tasks"
    body = {
        "job": "doudian_publish", "payload": {"record_id": "rec-cron"},
        "schedule_type": "cron", "schedule_expr": "*/5 * * * *",
        "assign_device": True, "device_ids": ["target"],
    }
    if prepare_feishu:
        body["prepare_feishu"] = True
    else:
        body["upstream"] = {"job": "doudian_publish", "result_key": "task_param"}
    response = client.post(endpoint, json=body)
    assert response.status_code == 200
    parent = response.json()
    assert parent["status"] == "计划中"
    assert parent["schedule_type"] == "cron"

    child_ids = set()
    previous_ack = None
    # 用立即执行触发两轮，模拟 Cron 到点，同时检查旧租约回报不能生成下游。
    for number in (1, 2):
        assert client.post(f"{endpoint}/{parent['task_id']}/run-now").status_code == 200
        claim = client.get("/dispatch/next", params={"device_id": "worker", "timeout": 0}).json()
        assert claim["task_id"] == parent["task_id"]
        if previous_ack:
            assert client.post("/dispatch/ack", json=previous_ack).json()["status"] == "执行中"
        ack = {
            "task_id": parent["task_id"], "leased_until": claim["leased_until"],
            "ok": True, "result": {"task_param": {"number": number}},
        }
        result = client.post("/dispatch/ack", json=ack).json()
        assert result["status"] == "计划中"
        child_id = result["payload"]["downstream_task_id"]
        assert child_id not in child_ids
        child_ids.add(child_id)
        assert client.post("/dispatch/ack", json=ack).json()["payload"]["downstream_task_id"] == child_id
        child = client.get("/dispatch/next", params={"device_id": "target", "timeout": 0}).json()
        assert child["task_id"] == child_id
        assert child["payload"]["task_param"] == {"number": number}
        previous_ack = ack

    children = [task for task in client.get(endpoint).json()["items"] if task["task_id"] in child_ids]
    assert len(children) == 2
    assert all(task["schedule_type"] == "immediate" for task in children)


def test_feishu_upstream_retries_and_creates_configured_downstream(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    from common.feishu.auth import FeishuApiError
    from taskhub_server.app import feishu_preparation

    monkeypatch.setattr("taskhub_server.app.main.prepare_next", lambda path: None)
    product = {"记录id": "rec-prepare", "上架属性": {"品牌": "A"}, "规格模板_list": {"颜色": ["红色"]}}
    attempts = []

    def load(source):
        assert source["record_id"] == "rec-prepare"
        attempts.append(source)
        if len(attempts) == 1:
            raise FeishuApiError("限流", code=1254290)
        return product

    monkeypatch.setattr(feishu_preparation, "_load_product", load)
    created = client.post("/api/admin/dispatch-tasks", json={
        "job": "doudian_publish", "prepare_feishu": True,
        "assign_device": True, "device_ids": ["worker"], "priority": 7,
        "payload": {"mode": "once", "task_param": {"record_id": "rec-prepare"}},
    })
    assert created.status_code == 200
    task = created.json()
    upstream = task["task_id"]
    assert task["job"] == "feishu_prepare_product"
    assert task["payload"]["_downstream_config"]["task"]["device_ids"] == ["worker"]
    params = {"device_id": "worker", "timeout": 0}
    claim = client.get("/dispatch/next", params=params).json()
    assert claim["task_id"] == upstream
    client.post("/dispatch/ack", json={
        "task_id": upstream, "leased_until": claim["leased_until"], "ok": False,
        "result": {"retryable": True, "error": "限流"},
    })
    rows = client.get("/api/admin/dispatch-tasks").json()["items"]
    assert len(rows) == 1 and rows[0]["status"] == "计划中"
    assert client.get("/dispatch/next", params=params).status_code == 204
    assert client.post(f"/api/admin/dispatch-tasks/{upstream}/run-now").status_code == 200
    claim = client.get("/dispatch/next", params=params).json()
    assert claim["task_id"] == upstream
    ack = {"task_id": upstream, "leased_until": claim["leased_until"], "result": {"task_param": product}}
    assert client.post("/dispatch/ack", json=ack).json()["status"] == "成功"
    taken = client.get("/dispatch/next", params=params).json()
    assert taken["task_id"] != upstream
    assert taken["device_id"] == "worker"
    assert taken["priority"] == 7
    assert taken["payload"]["task_param"] == product
    assert "task_params" not in taken["payload"]
    assert taken["payload"]["prepared_upstream_task_id"] == upstream
    rows = {row["task_id"]: row for row in client.get("/api/admin/dispatch-tasks").json()["items"]}
    assert rows[upstream]["payload"]["downstream_task_id"] == taken["task_id"]


def test_tmall_prepare_feishu_creates_tmall_downstream(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    """天猫上架 + 飞书准备：platform=tmall，ack 后生成 tmall_publish。"""
    monkeypatch.setattr("taskhub_server.app.main.prepare_next", lambda path: None)
    product = {
        "记录id": "rec-tmall",
        "链接编号": "LBLJ-TMALL",
        "上架属性": {"是否有护翼": "否"},
        "规格模板_list": {"大卷": {"价格": 19.9, "现货库存": 10}},
    }
    created = client.post(
        "/api/admin/dispatch-tasks",
        json={
            "job": "tmall_publish",
            "prepare_feishu": True,
            "assign_device": True,
            "device_ids": ["tmall-worker"],
            "payload": {
                "submit_mode": "formal",
                "record_id": "rec-tmall",
                "task_param": {"record_id": "rec-tmall"},
            },
        },
    )
    assert created.status_code == 200, created.text
    task = created.json()
    assert task["job"] == "feishu_prepare_product"
    assert task["payload"]["platform"] == "tmall"
    assert "tmall" in (task.get("env_packages") or [])
    assert "doudian" in (task.get("env_packages") or [])
    assert task["payload"]["_downstream_config"]["task"]["job"] == "tmall_publish"

    params = {"device_id": "tmall-worker", "timeout": 0}
    claim = client.get("/dispatch/next", params=params).json()
    assert claim["task_id"] == task["task_id"]
    ack = client.post(
        "/dispatch/ack",
        json={
            "task_id": task["task_id"],
            "leased_until": claim["leased_until"],
            "ok": True,
            "result": {"ok": True, "task_param": product},
        },
    )
    assert ack.json()["status"] == "成功"
    taken = client.get("/dispatch/next", params=params).json()
    assert taken["job"] == "tmall_publish"
    assert taken["payload"]["task_param"] == product
    assert taken["payload"]["record_id"] == "rec-tmall"
    assert taken["payload"]["link_no"] == "LBLJ-TMALL"
    assert taken["payload"]["submit_mode"] == "formal"
    assert taken["payload"]["prepared_upstream_task_id"] == task["task_id"]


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


def test_shop_account_multiple_login_devices_route_dispatch(client: TestClient):
    for device_id in ("box-a", "box-b", "box-c"):
        assert client.post("/api/admin/devices", json={"device_id": device_id}).status_code == 200
    assert client.post("/api/admin/shops", json={
        "shop_key": "device-shop", "name": "设备测试店", "channel": "抖音",
    }).status_code == 200
    endpoint = "/api/admin/shops/device-shop/accounts"
    assert client.post(endpoint, json={
        "account_name": "无效", "login_device_ids": ["unknown-device"],
    }).status_code == 400
    account = client.post(endpoint, json={
        "account_name": "运营", "login_device_ids": ["box-a", "box-b", "box-a"],
    }).json()
    assert account["login_device_ids"] == ["box-a", "box-b"]
    task = {"job": "doudian_publish", "shop_key": "device-shop", "account_name": "运营"}
    assert client.post("/api/admin/dispatch-tasks", json={
        **task, "assign_device": True, "device_id": "box-c",
    }).status_code == 400
    created = client.post("/api/admin/dispatch-tasks", json=task)
    assert created.status_code == 200
    assert client.get("/dispatch/next", params={"device_id": "box-c", "timeout": 0}).status_code == 204
    claimed = client.get("/dispatch/next", params={"device_id": "box-b", "timeout": 0})
    assert claimed.json()["task_id"] == created.json()["task_id"]
    updated = client.put(f"/api/admin/shop-accounts/{account['id']}", json={"login_device_ids": []})
    assert updated.json()["login_device_ids"] == []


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
        json={
            "account_name": "运营A",
            "phone": "13800000000",
            "password": "secret-pass",
        },
    )
    assert acc.status_code == 200, acc.text
    assert acc.json()["phone"] == "13800000000"
    assert acc.json()["login_id"] == "13800000000"
    assert acc.json()["has_password"] is True
    assert "password" not in acc.json()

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
    injected = body["payload"]["shop_info"]["accounts"][0]
    assert injected["phone"] == "13800000000"
    assert injected["password"] == "secret-pass"

    shops = client.get("/api/admin/shops")
    assert any(s["shop_key"] == "shop-a" for s in shops.json()["items"])
    listed_acc = next(
        a
        for s in shops.json()["items"]
        if s["shop_key"] == "shop-a"
        for a in s["accounts"]
        if a["account_name"] == "运营A"
    )
    assert listed_acc["phone"] == "13800000000"
    assert listed_acc["has_password"] is True
    assert "password" not in listed_acc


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
