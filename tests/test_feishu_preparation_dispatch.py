"""用临时 SQLite 验证飞书准备、上架和审核任务的创建、领取、回报与过期行为。"""

# datetime 和 timedelta 提供可控的调度时钟，无需等待真实到点。
from datetime import datetime, timedelta, timezone

# pytest 构造每个测试独立的临时库，TestClient 通过实际 HTTP 路由测试。
import pytest
from fastapi.testclient import TestClient

from taskhub_server.app import catalog, schedule_util, store, task_logs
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


def test_collection_dispatch_and_fanout(hub):
    """验证实际路由、临时凭据、同账号互斥、幂等确认和两个独立下游。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="快手测试店", channel="快手", shop_key="ks")
        for device in ("box-a", "box-b"):
            catalog.create_device(db.conn, device_id=device)
        catalog.create_account(db.conn, "ks", account_name="员工", password="mock-password",
                               phone="13800000000", login_device_ids=["box-a", "box-b"])
        db.conn.commit()
    request = {"job": "kwaixiaodian_video_collect", "shop_key": "ks", "payload": {}}
    created = client.post(ENDPOINT, json=request)
    assert created.status_code == 200, created.text
    assert "mock-password" not in created.text
    assert _take(client, "other").status_code == 204
    claim = _take(client, "box-a").json()
    assert claim["report_result"] and claim["payload"]["shop_info"]["accounts"][0]["password"] == "mock-password"
    repeated = client.post(ENDPOINT, json=request).json()
    assert repeated["task_id"] == claim["task_id"] and repeated["deduplicated"]
    assert _take(client, "box-b").status_code == 204
    result = {"batch_id": "a"*32, "shop_key": "ks", "total": 5}
    done = _ack(client, claim, ok=True, result=result)
    children = done["payload"]["downstream_task_ids"]
    assert len(children) == 2
    assert children == _ack(client, claim, ok=True, result=result)["payload"]["downstream_task_ids"]
    # 子任务命中时，按组分页也必须同时返回采集入口和另一个分支。
    group = client.get(ENDPOINT, params={"grouped": True, "limit": 1, "job": next(iter(children))}).json()
    assert group["total"] == 1 and len(group["items"]) == 3
    wid = group["items"][0]["workflow_id"]
    assert wid.startswith("wf-") and all(item["workflow_id"] == wid for item in group["items"])
    assert len(client.get(ENDPOINT, params={"grouped": True, "q": wid}).json()["items"]) == 3
    for job in children:
        child = _take(client, "other").json()
        assert child["job"] in children
        # 即使入口已完成，仍在执行的下游也必须拦截整组删除。
        assert client.post(ENDPOINT + "/batch", json={"action": "delete", "workflow_id": wid}).status_code == 409
        assert client.get(ENDPOINT).json()["total"] == 3
        assert "shop_info" not in child["payload"] and child["payload"]["batch_id"] == result["batch_id"]
        _ack(client, child, ok=job != next(iter(children)), error="测试失败")
    assert _take(client, "other").status_code == 204
    # 模拟旧数据库只有参数里的双向关系，恢复之后仍能按组操作。
    with db.lock:
        db.conn.execute("DELETE FROM workflow_members")
        store._restore_workflows(db.conn)
        store._restore_workflows(db.conn)
        db.conn.commit()
    restored = client.get(ENDPOINT, params={"grouped": True, "job": next(iter(children))}).json()
    assert restored["total"] == 1 and len(restored["items"]) == 3
    wid = restored["items"][0]["workflow_id"]
    batch = ENDPOINT + "/batch"
    retried = client.post(batch, json={"workflow_id": wid, "action": "resume"}).json()
    assert retried["ok_ids"] == [next(iter(children.values()))]
    assert client.post(batch, json={"workflow_id": wid, "action": "resume"}).status_code == 409
    assert client.post(batch, json={"workflow_id": wid, "action": "cancel"}).json()["ok_ids"] == retried["ok_ids"]
    assert _take(client, "other").status_code == 204
    deleted = client.post(batch, json={"workflow_id": wid, "action": "delete"})
    assert deleted.status_code == 200 and deleted.json()["deleted_tasks"] == 3
    assert client.get(ENDPOINT, params={"grouped": True}).json()["total"] == 0


def _ack(client, claim, **outcome):
    return client.post("/dispatch/ack", json={
        "task_id": claim["task_id"], "leased_until": claim["leased_until"],
        "run_id": claim["run_id"], **outcome,
    }).json()


def test_pdd_daily_fanout_routes_each_item_to_shop_account_and_device(hub):
    """每日利润计划一次领单展开多个单元，每个 item 独立路由且带店铺执行上下文。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="拼多多测试店", channel="拼多多", shop_key="SHOP-A")
        catalog.create_device(db.conn, device_id="box-a")
        catalog.create_device(db.conn, device_id="box-b")
        catalog.create_account(db.conn, "SHOP-A", account_name="pdd员工", password="mock-password",
                               phone="13800000000", login_device_ids=["box-a"])
        store.create_app(db.conn, job_name="pdd_daily_plan", env_packages=["pdd"], max_concurrency=1)
        store.create_app(db.conn, job_name="pdd_daily_unit", env_packages=["pdd"], max_concurrency=3)
        db.conn.commit()
    fanout = {"job": "pdd_daily_unit", "field": "items"}
    created = client.post(ENDPOINT, json={
        "job": "pdd_daily_plan",
        "payload": {"run_id": "RUN-1", "run_date": "2026-12-27", "fanout": fanout},
    })
    assert created.status_code == 200, created.text
    root = _take(client, "a").json()
    assert root["job"] == "pdd_daily_plan" and root["report_result"]
    assert "fanout" not in root["payload"]
    base = {"run_id": "RUN-1", "run_date": "2026-12-27", "shop_id": "SHOP-A", "shop_key": "SHOP-A"}
    items = [
        {**base, "unit_key": "RUN-1:SHOP-A:stable_cost_detail", "data_type": "stable_cost_detail",
         "scope": "稳定成本推广", "device_id": "box-a", "account_note": "不是账号名"},
        {**base, "unit_key": "RUN-1:SHOP-A:product_summary", "data_type": "product_summary",
         "scope": "商品总成交", "device_id": "box-a", "account_note": "不是账号名"},
    ]
    done = _ack(client, root, ok=True, result={"ok": True, "items": items})
    assert done.get("status") == "成功", done.get("error") or done
    children = done["payload"]["downstream_task_ids"]
    assert len(children) == 2
    assert _take(client, "box-b").status_code == 204
    seen = []
    for _ in range(2):
        child = _take(client, "box-a").json()
        assert child["job"] == "pdd_daily_unit"
        assert child["payload"]["item"] in items
        assert "fanout" not in child["payload"]
        assert child["payload"]["shop_info"]["shop_key"] == "SHOP-A"
        account = child["payload"]["shop_info"]["accounts"][0]
        assert account["account_name"] == "pdd员工" and account["password"] == "mock-password"
        seen.append(child["task_id"])
        assert _ack(client, child, ok=True, result={"ok": True, "status": "成功"})["status"] == "成功"
    assert set(seen) == set(children.values())
    assert _take(client, "box-a").status_code == 204


@pytest.fixture
def same_name_shops(hub):
    # 天猫先登记，占用裸店名编号；抖音使用独立编号，只有它绑定目标账号。
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="测试旗舰店", channel="天猫", shop_key="测试旗舰店")
        catalog.create_account(db.conn, "测试旗舰店", account_name="天猫账号")
        catalog.create_shop(db.conn, name="测试旗舰店", channel="抖音", shop_key="dy-test")
        catalog.create_account(db.conn, "dy-test", account_name="测试旗舰店:数据员")
        db.conn.commit()
    return client


@pytest.mark.parametrize("key", ["", "测试旗舰店", "dy-test"])
def test_dispatch_matches_channel_before_preparation(same_name_shops, key):
    client = same_name_shops
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish", "prepare_feishu": True, "shop_key": key,
        "account_name": "测试旗舰店:数据员",
        "payload": {"record_id": "rec-test", "channel": " 抖音 ", "shop": " 测试旗舰店 "},
    })
    assert response.status_code == 200, response.text
    assert response.json()["shop_key"] == "dy-test"
    claim = _take(client, "box-a").json()
    assert claim["payload"]["source"]["channel"] == "抖音"
    done = _ack(client, claim, ok=True, result={"task_param": {"记录id": "rec-test"}})
    child = client.get(f"{ENDPOINT}/{done['payload']['downstream_task_id']}").json()
    assert (child["shop_key"], child["account_name"]) == ("dy-test", "测试旗舰店:数据员")
    assert child["payload"]["shop_info"]["channel"] == "抖音"


@pytest.mark.parametrize("fields", [
    {"channel": "抖音", "shop": "测试旗舰店"},
    {"channel": "抖音", "shop_name": "测试旗舰店"},
    {"payload": {"销售渠道": "抖音", "销售店铺": "测试旗舰店"}},
    {"payload": {"task_param": {"channel": "抖音", "shop": "测试旗舰店"}}},
    {"payload": {"task_params": {"销售渠道": "抖音", "销售店铺": "测试旗舰店"}}},
    {"channel": "抖音", "shop_key": "测试旗舰店"},
    {"payload": {"channel": "抖音"}, "shop_key": "dy-test"},
    {"shop_key": "dy-test"},
])
def test_direct_dispatch_resolves_shop_and_only_enabled_account(same_name_shops, fields):
    response = same_name_shops.post(ENDPOINT, json={"job": "doudian_publish", **fields})
    assert response.status_code == 200, response.text
    task = response.json()
    assert (task["shop_key"], task["account_name"]) == ("dy-test", "测试旗舰店:数据员")


@pytest.mark.parametrize("channel, job", [("天猫", "tmall_publish"), ("拼多多", "pdd_publish")])
def test_dispatch_uses_current_catalog_not_copied_shop_info(same_name_shops, channel, job):
    client = same_name_shops
    db = client.app.state.db
    if channel == "拼多多":
        with db.lock:
            catalog.create_shop(db.conn, name="测试旗舰店_拼多多", channel=channel, shop_key="pdd-test")
            catalog.create_account(db.conn, "pdd-test", account_name="拼多多账号")
            db.conn.commit()
    response = client.post(ENDPOINT, json={
        "job": job, "payload": {"channel": channel, "shop": "测试旗舰店",
                               "shop_info": {"shop_key": "dy-test", "channel": "抖音"}},
    })
    assert response.status_code == 200, response.text
    task = response.json()
    assert task["account_name"] == channel + "账号"
    assert task["payload"]["shop_info"]["shop_key"] == task["shop_key"]
    assert task["payload"]["shop_info"]["channel"] == channel


def test_disabled_shop_does_not_route_to_namesake(same_name_shops):
    client = same_name_shops
    db = client.app.state.db
    with db.lock:
        catalog.update_shop(db.conn, "dy-test", enabled=False)
        db.conn.commit()
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish", "channel": "抖音", "shop_key": "测试旗舰店",
    })
    assert response.status_code == 400 and "未启用" in response.json()["detail"]
    assert client.get(ENDPOINT).json()["items"] == []


@pytest.mark.parametrize("changes, error", [
    ({"account_name": "天猫账号"}, "账号不属于该店铺"),
    ({"account_name": "测试旗舰店:数据员", "payload": {"子账号": "天猫账号"}}, "账号不一致"),
    ({"shop_key": "different-key"}, "shop_key"),
    ({"channel": "天猫"}, "渠道"),
    ({"shop": "未登记店"}, "未登记店"),
    ({"payload": {"channel": "天猫", "shop": "测试旗舰店"}}, "渠道"),
])
def test_dispatch_never_falls_back_to_another_shop(same_name_shops, changes, error):
    request = {"job": "doudian_publish", "channel": "抖音", "shop": "测试旗舰店"}
    response = same_name_shops.post(ENDPOINT, json={**request, **changes})
    assert response.status_code == 400 and error in response.json()["detail"]
    assert same_name_shops.get(ENDPOINT).json()["items"] == []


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


def test_doudian_review_follows_actual_worker_and_reuses_one_task(hub):
    """从飞书准备跑完整条链路，使用可控时钟核对等待期间释放设备和重复回报幂等。"""
    client, clock = hub
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish", "prepare_feishu": True,
        "payload": {"record_id": "rec-test", "update_feishu": False, "write_db": False, "ensure_login": False},
        "assign_device": True, "device_ids": ["box-a", "box-b"],
    })
    assert response.status_code == 200, response.text
    prepare = _take(client, "box-a").json()
    product = {"记录id": "rec-test", "链接编号": "link-test",
               "上架属性": {"图片": [{"attachmentToken": "private-example", "name": "素材.jpg"}]}}
    _ack(client, prepare, ok=True, result={"task_param": product})
    def output(task):
        # 输出按任务和批次共同定位，防止再次查询覆盖此前的审核中记录。
        return client.get(f"{ENDPOINT}/{task['task_id']}/runs/{task['run_id']}/output").json()

    assert output(prepare)["查询结果"]["链接编号"] == "link-test"
    assert output(prepare)["查询结果"]["上架属性"]["图片"] == [{"name": "素材.jpg"}]
    publish = _take(client, "box-b").json()
    assert publish["defer_doudian_review"] and publish["report_result"]
    receipt = {
        "product_id": "123", "product_url": "https://example.com/item/123", "record_id": "rec-test",
        "product": product, "shop": "测试店铺",
        "progress": {"attempt": 1, "seen_pending": True, "errors": 0, "missing": 0},
    }
    submitted = _ack(client, publish, ok=True, result={"pending_review": receipt})
    assert submitted["status"] == "成功"
    child_id = submitted["payload"]["downstream_task_id"]
    assert output(publish)["查询参数"]["product_id"] == "123"
    duplicate = _ack(client, publish, ok=True, result={"pending_review": receipt})
    assert duplicate["payload"]["downstream_task_id"] == child_id
    child = client.get(f"{ENDPOINT}/{child_id}").json()
    assert child["job"] == "doudian_publish_check"
    assert child["status"] == "计划中" and child["device_ids"] == ["box-b"]
    assert child["next_run_at"] == schedule_util.format_iso(clock[0] + timedelta(seconds=30))
    assert child["payload"]["upstream_task_id"] == publish["task_id"]
    assert child["payload"]["pending_review"] == receipt
    assert "task_param" not in child["payload"]
    assert all(child["payload"][key] is False for key in ("update_feishu", "write_db", "ensure_login"))
    assert _take(client, "box-b").status_code == 204
    clock[0] += timedelta(seconds=30)
    assert _take(client, "box-a").status_code == 204
    check = _take(client, "box-b").json()
    assert check["report_result"] and check["task_id"] == child_id
    assert check["payload"]["review_retry"] == receipt["progress"]
    assert check["env_packages"] == ["doudian"]
    # 查询先启动时，同机仍可上架；上架未完成时，下一轮到期查询也能被领取。
    client.post(ENDPOINT, json={"job": "doudian_publish", "assign_device": True, "device_id": "box-b"})
    other = _take(client, "box-b").json()
    assert other["job"] == "doudian_publish"
    retry = {"attempt": 2, "seen_pending": True, "errors": 0, "missing": 0}
    waiting = _ack(client, check, ok=True, result={"review_retry": retry})
    assert waiting["status"] == "计划中" and not waiting["consumer"] and waiting["leased_until"] is None
    assert waiting["next_run_at"] == schedule_util.format_iso(clock[0] + timedelta(seconds=30))
    assert _take(client, "box-b").status_code == 204
    clock[0] += timedelta(seconds=30)
    again = _take(client, "box-b").json()
    assert again["task_id"] == child_id and again["run_id"] != check["run_id"]
    assert client.get(f"{ENDPOINT}/{other['task_id']}").json()["status"] == "执行中"
    _ack(client, other, ok=True, result={})
    assert again["payload"]["review_retry"] == retry
    assert again["payload"]["pending_review"] == receipt
    assert _ack(client, check, ok=True, result={})["status"] == "执行中"
    rejected = {"report": {"商品核验": "审核驳回", "审核原因": "类目错误", "商品ID": "123"}}
    assert _ack(client, again, ok=True, result=rejected)["status"] == "成功"
    assert output(again)["执行结果"] == "审核驳回"
    assert output(again)["审核原因"] == "类目错误"
    assert output(check)["执行结果"] == "审核中"
    assert client.get(f"{ENDPOINT}/{child_id}").json()["output_summary"] == "审核驳回"
    assert client.get(f"{ENDPOINT}/{child_id}/runs/{publish['run_id']}/output").status_code == 404
    assert len(client.get(ENDPOINT).json()["items"]) == 4


@pytest.mark.parametrize(("job", "state"), [
    ("doudian_publish", "详情可见"), ("doudian_publish_check", "审核通过"),
])
def test_published_output_keeps_exact_link(hub, job, state):
    # 长商品 ID 需要按字符串原样返回，输出也不能复制无关的浏览器上下文。
    client, _ = hub
    client.post(ENDPOINT, json={"job": job})
    claim = _take(client, "box-a").json()
    pid = "3860000000000000001"
    url = f"https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id={pid}"
    report = {"商品核验": state, "商品ID": pid, "商品链接": url, "cookie": "private-example"}
    done = _ack(client, claim, ok=True, result={"report": report})
    assert done["output_summary"] == "上架成功"
    path = f"{ENDPOINT}/{claim['task_id']}/runs/{claim['run_id']}/output"
    assert client.get(path).json() == {"执行结果": "上架成功", "商品ID": pid, "商品链接": url}


@pytest.mark.parametrize(("ok", "skipped", "result", "status"), [
    (True, False, {"report": {"product_id": "123"}}, "成功"),
    (True, False, None, "成功"),
    (True, True, {"pending_review": {"product_id": "123"}}, "已跳过"),
    (False, False, {"pending_review": {"product_id": "123"}}, "失败"),
    (True, False, {"pending_review": {"product_id": ""}}, "失败"),
])
def test_only_pending_submissions_create_a_check(hub, ok, skipped, result, status):
    """兼容旧 Worker 和买家页已可访问的直接成功，失败和跳过也不生成下游。"""
    client, _ = hub
    client.post(ENDPOINT, json={"job": "doudian_publish"})
    claim = _take(client, "box-a").json()
    done = _ack(client, claim, ok=ok, skipped=skipped, result=result)
    assert done["status"] == status
    assert "downstream_task_id" not in done["payload"]
    assert len(client.get(ENDPOINT).json()["items"]) == 1


@pytest.mark.parametrize("attempt", [0, 60, "invalid"])
def test_doudian_review_bad_retry_cannot_run_forever(hub, attempt):
    client, _ = hub
    response = client.post(ENDPOINT, json={"job": "doudian_publish_check", "payload": {
        "pending_review": {"product_id": "123"},
    }})
    assert response.status_code == 200, response.text
    claim = _take(client, "box-a").json()
    done = _ack(client, claim, ok=True, result={"review_retry": {"attempt": attempt}})
    assert done["status"] == "失败"
    assert "审核" in done["error"]


def test_recurring_publish_creates_one_review_per_pending_run(hub):
    """每轮上架独立关联自己的商品，重复 ack 不新增审核，直接成功不继承上轮的审核链接。"""
    client, clock = hub
    response = client.post(ENDPOINT, json={
        "job": "doudian_publish", "schedule_type": "cron", "schedule_expr": "*/5 * * * *",
    })
    assert response.status_code == 200, response.text
    children = set()
    start = clock[0]
    for index, pid in enumerate(("123", "456", None), start=1):
        clock[0] = start + timedelta(minutes=5 * index)
        claim = _take(client, "box-a").json()
        assert claim["job"] == "doudian_publish" and claim["defer_doudian_review"]
        result = {"pending_review": {"product_id": pid}} if pid else {}
        done = _ack(client, claim, ok=True, result=result)
        assert done["status"] == "计划中"
        duplicate = _ack(client, claim, ok=True, result=result)
        assert done["payload"] == duplicate["payload"]
        if not pid:
            assert "downstream_task_id" not in done["payload"]
            continue
        child_id = done["payload"]["downstream_task_id"]
        assert child_id not in children
        children.add(child_id)
        clock[0] += timedelta(seconds=30)
        check = _take(client, "box-a").json()
        assert check["task_id"] == child_id
        assert check["payload"]["pending_review"]["product_id"] == pid
        assert "downstream_task_id" not in check["payload"]
        _ack(client, check, ok=True, result={})
    assert len(client.get(ENDPOINT).json()["items"]) == 3
    grouped = client.get(ENDPOINT, params={"grouped": True}).json()
    assert grouped["total"] == 3 and len(grouped["items"]) == 5
    roots = [s for s in grouped["items"] if s["historical"]]
    assert len({r["workflow_id"] for r in roots}) == 3
    assert all(r["status"] == "成功" for r in roots)
    assert client.post(ENDPOINT + "/batch", json={
        "workflow_id": roots[0]["workflow_id"], "action": "cancel",
    }).status_code == 409

    # 删除历史轮次仅移除本轮关系和专属下游，不能级联删除周期入口及另外两轮。
    wid = next(s["workflow_id"] for s in grouped["items"] if s["task_id"] in children)
    deleted = client.post(ENDPOINT + "/batch", json={"action": "delete", "workflow_id": wid})
    assert deleted.status_code == 200 and deleted.json()["deleted_tasks"] == 1
    remaining = client.get(ENDPOINT, params={"grouped": True}).json()
    assert remaining["total"] == 2 and all(r["workflow_id"] != wid for r in remaining["items"])
    assert client.get(ENDPOINT).json()["total"] == 2


def test_batch_delete_workflows_is_atomic(hub):
    """选中同名的两个不同工作流，领取中的一组应阻止整批删除。"""
    client, _ = hub
    for name in ("甲", "乙", "丙"):
        result = client.post(ENDPOINT, json={"job": "feishu_query_records", "workflow_name": "同名",
                                             "payload": {"name": name}})
        assert result.status_code == 200
    groups = client.get(ENDPOINT, params={"grouped": True}).json()["items"]
    ids = {g["task_id"]: g["workflow_id"] for g in groups}
    assert len(set(ids.values())) == 3
    claim = _take(client, "box-a").json()
    running = ids.pop(claim["task_id"])
    first, other = ids.values()
    batch = ENDPOINT + "/batch"
    body = {"action": "delete", "workflow_ids": [first, running]}
    assert client.post(batch, json=body).status_code == 409
    assert client.post(batch, json={**body, "task_ids": list(ids)}).status_code == 400
    assert client.post(batch, json={**body, "workflow_ids": [first, "missing"]}).status_code == 409
    assert client.get(ENDPOINT).json()["total"] == 3
    _ack(client, claim, ok=True, result={})
    result = client.post(batch, json=body)
    assert result.status_code == 200 and result.json()["deleted_tasks"] == 2
    remaining = client.get(ENDPOINT, params={"grouped": True}).json()["items"]
    assert [r["workflow_id"] for r in remaining] == [other]
    assert client.post(batch, json=body).status_code == 409


def test_disabled_review_job_keeps_original_synchronous_verification(hub):
    """管理员暂时停用审核应用时不应交出尚未核验的回执。"""
    client, _ = hub
    path = "/api/admin/apps/doudian_publish_check"
    response = client.put(path, json={"enabled": False})
    assert response.status_code == 200, response.text
    client.post(ENDPOINT, json={"job": "doudian_publish"})
    claim = _take(client, "box-a").json()
    assert claim["defer_doudian_review"] is False


@pytest.mark.parametrize("seen", [True, False])
def test_review_pending_after_sixty_checks(hub, seen):
    # 已确认在审的任务只延后下次查询，不能因为平台审核慢就结束。
    client, _ = hub
    client.post(ENDPOINT, json={"job": "doudian_publish_check", "payload": {
        "pending_review": {"product_id": "123"}, "review_retry": {"attempt": 59, "seen_pending": seen},
    }})
    claim = _take(client, "box-a").json()
    retry = {"attempt": 60, "seen_pending": seen, "missing": 4, "errors": 0}
    done = _ack(client, claim, ok=True, result={"review_retry": retry})
    assert done["payload"]["review_retry"] == retry
    assert done["status"] == "计划中" and done["output_summary"] == "审核中"


def test_object_fanout_barrier(hub):
    """飞书查询只返回数组，失败步骤重试前汇总应用不可领取。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        for name in ("query_rows", "handle_row", "summarize"):
            store.create_app(db.conn, job_name=name, max_concurrency=3)
        db.conn.commit()
    cfg = {"job": "handle_row", "key": "id", "field": "data.records", "after": ["summarize"]}
    assert client.post(ENDPOINT, json={"job": "query_rows", "payload": {"fanout": cfg}}).status_code == 200
    root = _take(client, "a").json()
    assert root["report_result"] and "fanout" not in root["payload"]
    result = {"data": {"records": [{"id": 1}, {"id": 2}, {"id": 1}]}}
    done = _ack(client, root, ok=True, result=result)
    assert done["status"] == "成功", done
    assert len(done["payload"]["downstream_task_ids"]) == 3
    assert _ack(client, root, ok=True, result=result)["payload"]["downstream_task_ids"] == done["payload"]["downstream_task_ids"]
    repeated = client.post(ENDPOINT, json={"job": "query_rows", "payload": {"fanout": cfg}}).json()
    assert repeated["task_id"] == root["task_id"] and repeated["deduplicated"]
    first, second = [_take(client, d).json() for d in ("a", "b")]
    assert {i["payload"]["item"]["id"] for i in (first, second)} == {1, 2}
    _ack(client, second, ok=True)
    _ack(client, first, ok=False, error="模拟失败")
    assert _take(client, "c").status_code == 204
    wid = client.get(ENDPOINT, params={"grouped": True}).json()["items"][0]["workflow_id"]
    assert client.post(ENDPOINT+"/batch", json={"action":"resume","workflow_id":wid}).json()["ok_ids"] == [first["task_id"]]
    retry = _take(client, "a").json()
    _ack(client, retry, ok=True)
    _ack(client, retry, ok=True)
    summary = _take(client, "a").json()
    assert summary["job"] == "summarize" and summary["payload"]["batch_id"] == first["payload"]["batch_id"]
    assert _take(client, "b").status_code == 204


def test_kwai_page_retry_and_join(hub):
    """快手首页固定会话设备，最后一页重试成功才放行两个飞书应用。"""
    client, clock = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="快手测试店", channel="快手", shop_key="ks")
        catalog.create_account(db.conn, "ks", account_name="员工", password="fake", phone="13800000000")
        db.conn.commit()
    assert client.post(ENDPOINT, json={"job":"kwaixiaodian_video_collect","shop_key":"ks"}).status_code == 200
    root = _take(client, "a").json()
    assert root["payload"]["_paginate"]
    receipt = {"batch_id": "b"*32, "shop_key":"ks"}
    result = {**receipt, "items":[{"day":"2025-01-01","number":n,"size":100,"total":240} for n in (2,3,2)]}
    done = _ack(client, root, ok=True, result=result)
    assert done["status"] == "成功", done
    assert _take(client, "b").status_code == 204
    pages = [_take(client, "a").json() for _ in range(2)]
    for page in pages:
        assert page["job"] == "kwaixiaodian_video_page"
        assert page["payload"]["shop_info"]["accounts"][0]["password"] == "fake"
    def finish(page):
        item = page["payload"]["item"]
        _ack(client, page, ok=True, result={**receipt,"day":item["day"],"page":item["number"]})
    finish(pages[1])
    _ack(client, pages[0], ok=False, error="网络异常")
    assert _take(client, "b").status_code == 204
    clock[0] += timedelta(seconds=11)
    finish(_take(client, "a").json())
    assert {_take(client, "b").json()["job"] for _ in range(2)} == {"feishu_kwai_video_sync","feishu_kwai_delivery_check"}


def test_split_cron_no_overlap(hub):
    """同一计划只发一份，上一轮未完成不能再次领取，下一轮用新的批次。"""
    client, clock = hub
    db = client.app.state.db
    with db.lock:
        store.create_app(db.conn, job_name="handle_record")
        db.conn.commit()
    request = {"workflow_name":" 每日订单 ", "job":"feishu_query_records", "schedule_type":"cron", "schedule_expr":"*/5 * * * *",
               "payload":{"fanout":{"field":"items","job":"handle_record","key":"record_id"}}}
    root = client.post(ENDPOINT, json=request).json()
    assert client.post(ENDPOINT, json=request).json()["task_id"] == root["task_id"]
    clock[0] += timedelta(minutes=5)
    result = {"items":[{"record_id":"abc"}]}
    _ack(client, _take(client, "a").json(), ok=True, result=result)
    child = _take(client, "b").json()
    clock[0] += timedelta(minutes=5)
    assert _take(client, "a").status_code == 204
    _ack(client, child, ok=True)
    _ack(client, _take(client, "a").json(), ok=True, result=result)
    assert _take(client, "b").json()["payload"]["batch_id"] != child["payload"]["batch_id"]

    # 两轮共用计划名称，按组号检索和改名仅影响对应轮次。
    wid = root["workflow_id"]
    def search(term, grouped=True):
        return client.get(ENDPOINT, params={"workflow":term,"grouped":grouped}).json()["total"]
    assert search("订单") == 2
    assert search(wid.upper()) == 1
    assert search(wid, False) == 2
    assert client.post(ENDPOINT+"/batch",json={"workflow_id":wid,"action":"rename","workflow_name":"首轮"}).status_code == 200
    assert search("首轮", False) == 2
    assert search("每日订单") == 1


def test_large_workflow_pages(hub, monkeypatch):
    """用模拟飞书分页验证超过两千条时服务端完整派发，并拦截重复游标。"""
    from common.feishu.bitable import BitableClient  # 复用真实分页逻辑，仅替换网络层。

    api = BitableClient(app_id="test", app_secret="test")
    monkeypatch.setattr(api, "_headers", lambda: {})
    monkeypatch.setattr(api, "_parse", lambda response: response)

    def page(url, params, **kwargs):
        start = int(params.get("page_token", 0))
        end = min(2001, start + params["page_size"])
        return {"items": [{"record_id": str(i)} for i in range(start, end)],
                "has_more": end < 2001, "page_token": str(end)}

    monkeypatch.setattr(api.session, "get", page)
    items = api.list_records("test", "table", page_size=500, max_pages=None)
    assert len(items) == 2001
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        store.create_app(db.conn, job_name="handle_record")
        db.conn.commit()
    client.post(ENDPOINT, json={"job":"feishu_query_records", "workflow_name":"大批量",
        "payload":{"fanout":{"field":"items","job":"handle_record","key":"record_id"}}})
    _ack(client, _take(client, "a").json(), ok=True, result={"items":items})
    assert client.get(ENDPOINT, params={"workflow":"大批量","job":"handle_record"}).json()["total"] == 2001
    monkeypatch.setattr(api.session, "get", lambda *a, **kw: {"items":[{}], "has_more":True, "page_token":"same"})
    with pytest.raises(ValueError, match="游标"):
        api.list_records("test", "table", max_pages=None)


@pytest.mark.parametrize("start,total,count", [(1,100,100),(2,"100",99),(2,1,0),(1,0,0)])
def test_page_fanout(hub, start, total, count):
    """首页只探测页数时完整派发，已入库时跳过首页。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        store.create_app(db.conn, job_name="fetch_page")
        db.conn.commit()
    cfg = {"mode":"pages", "field":"data.pages", "start_page":start, "job":"fetch_page"}
    client.post(ENDPOINT, json={"job":"feishu_query_records","payload":{"fanout":cfg}})
    _ack(client, _take(client,"a").json(), ok=True, result={"data":{"pages":total}})
    result = client.get(ENDPOINT, params={"job":"fetch_page","limit":100}).json()
    assert result["total"] == count
    assert sorted(row["payload"]["item"]["page"] for row in result["items"]) == list(range(start,int(total)+1))


def test_channel_directory(hub):
    """渠道可以先于店铺存在，历史渠道也能被发现，新增渠道不继承抖店平台。"""
    client, _ = hub
    endpoint = "/api/admin/channels"
    shops = "/api/admin/shops"
    data = {"name":" 新渠道 ", "platform":"new_channel"}
    assert client.post(endpoint, json=data).status_code == 200
    assert client.post(endpoint, json=data).status_code == 409
    assert client.post(endpoint, json={"name":"抖音"}).status_code == 409
    assert client.post(endpoint, json={"name":"  "}).status_code == 400
    assert client.post(shops, json={"name":"测试店","channel":"历史渠道"}).status_code == 200
    directory = {i["name"]:i["platform"] for i in client.get(endpoint).json()["items"]}
    assert directory["新渠道"] == "new_channel"
    assert "历史渠道" in directory
    assert directory["快手"] == "kwaixiaodian"
    row = client.post(shops, json={"name":"测试店","channel":"新渠道"}).json()
    assert row["platform"] == "new_channel"
    # 只传账号组编号也要阻断不匹配的上架任务，避免把跨平台账号交给错误脚本。
    wrong = client.post(ENDPOINT, json={"job":"doudian_publish","shop_key":row["shop_key"]})
    assert wrong.status_code == 400 and "渠道" in wrong.json()["detail"]
    task = client.post("/api/admin/product-tasks", json={"channel":"新渠道","shop":"测试店"})
    assert task.status_code == 200 and task.json()["channel"] == "新渠道"
    assert client.delete(shops + "/" + row["shop_key"]).status_code in (200,204)
    assert "新渠道" in {i["name"] for i in client.get(endpoint).json()["items"]}


def test_doudian_publish_modes_shared_by_workers(same_name_shops, monkeypatch):
    """用临时网关验证两台设备、后台和 CLI 看到同一份状态，不连接外网。"""
    from doudian.publish import auto  # 使用真实选路函数，仅替换 HTTP 传输。

    client = same_name_shops
    db = client.app.state.db
    with db.lock:
        another = catalog.create_shop(db.conn, name="另一店", channel="抖音")
        db.conn.commit()
    path = "/api/admin/settings/doudian-publish-modes"
    items = client.get(path).json()["items"]
    assert [x["name"] for x in items].count("测试旗舰店") == 1
    assert all(not x["browser"] and "accounts" not in x for x in items)
    ids = [x["id"] for x in items if x["name"] in ("测试旗舰店", "另一店")]
    assert client.put(path, json={"shop_ids": ids + [99999], "browser": True}).status_code == 400
    assert client.get(path).json()["items"] == items
    assert client.put(path, json={"shop_ids": ids, "browser": True}).status_code == 200

    class Worker:
        def _call(self, method, url, params=None, body=None):
            response = client.request(method, url, params=params, json=body)
            response.raise_for_status()
            return response.json()

    monkeypatch.setattr(auto, "_mode_client", Worker)
    assert auto._browser_mode("测试旗舰店")
    auto._set_browser_mode("测试旗舰店", False)
    assert not auto._browser_mode("测试旗舰店") and auto._browser_mode("另一店")
    auto._set_browser_mode("测试旗舰店", True, automatic=True)
    rows = {x["name"]: x for x in client.get(path).json()["items"]}
    assert rows["测试旗舰店"]["source"] == "automatic" and rows["测试旗舰店"]["changed_at"]
    assert rows["另一店"]["id"] == another["id"] and rows["另一店"]["source"] == "manual"
    assert client.get(path, params={"shop": "无此店"}).status_code == 404
    assert client.post("/api/worker/doudian-publish-modes",
                       json={"shop": "测试旗舰店", "browser": False}).status_code == 400
    monkeypatch.setenv("TASKHUB_TOKEN", "test-only")
    assert client.get(path).status_code == 401
    assert client.put(path, json={"shop_ids": ids, "browser": False}).status_code == 401


@pytest.mark.parametrize("job,channel", [
    ("doudian_publish", "抖音"), ("tmall_publish", "天猫"), ("pdd_publish", "拼多多"),
])
def test_publish_downgrade_switch_and_shop_scope(same_name_shops, job, channel):
    """同名店铺按渠道隔离。关闭保留选择，删除再新建应用不继承旧选择。"""
    client = same_name_shops
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="测试旗舰店", channel="拼多多", shop_key="pdd-test")
        db.conn.commit()
    apps = "/api/admin/apps"
    path = apps + "/" + job
    modes = "/api/admin/settings/publish-modes/" + job
    client.delete(path)
    created = client.post(apps, json={"job_name": job, "downgrade_enabled": True})
    assert created.json()["downgrade_enabled"] is True
    assert client.put(path, json={"description": "改说明"}).json()["downgrade_enabled"] is True
    items = client.get(modes).json()["items"]
    selected = [row for row in items if row["name"] == "测试旗舰店"]
    assert len(selected) == 1
    with db.lock:
        shops = catalog.list_shops(db.conn, with_accounts=False)
    wrong = next(row["id"] for row in shops if row["channel"] != channel)
    assert client.put(modes, json={"shop_ids": [wrong], "browser": True}).status_code == 400
    change = {"shop_ids": [selected[0]["id"]], "browser": True}
    assert client.put(modes, json=change).json()["items"][0]["browser"]
    assert client.put(path, json={"downgrade_enabled": False}).status_code == 200
    assert client.get(modes).json() == {"enabled": False, "items": []}
    assert client.put(modes, json=change).status_code == 409
    if job == "doudian_publish":
        assert client.post("/api/worker/doudian-publish-modes",
                           json={"shop": "测试旗舰店", "browser": True}).status_code == 409
    assert not next(a for a in client.get(apps).json()["items"] if a["job_name"] == job)["downgrade_enabled"]
    assert client.put(path, json={"downgrade_enabled": True}).status_code == 200
    assert client.get(modes, params={"shop": "测试旗舰店"}).json()["items"][0]["browser"]
    assert client.delete(path).status_code == 200
    assert not client.post(apps, json={"job_name": job}).json()["downgrade_enabled"]
    client.put(path, json={"downgrade_enabled": True})
    assert not any(row["browser"] for row in client.get(modes).json()["items"])


def test_non_publish_app_rejects_downgrade(hub):
    client, _ = hub
    apps = "/api/admin/apps"
    assert client.post(apps, json={"job_name": "ordinary", "downgrade_enabled": True}).status_code == 400
    assert client.post(apps, json={"job_name": "ordinary"}).status_code == 200
    assert client.put(apps + "/ordinary", json={"downgrade_enabled": True}).status_code == 400
    assert client.get("/api/admin/settings/publish-modes/ordinary").status_code == 400
