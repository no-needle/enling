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
def ai_user(hub, monkeypatch):
    """使用真实 JWT 和测试用户，签发助手凭据后不能直接调管理接口。"""
    from taskhub_server.app import iam, security
    monkeypatch.setenv("TASKHUB_JWT_SECRET", "isolated-test-secret-for-agent-approval-only")
    client, _ = hub
    db = client.app.state.db

    def _login(name, role=iam.ROLE_ADMIN):
        with db.lock:
            person = iam.create_user(db.conn, username=name, password="test-password", role_keys=[role])
            db.conn.commit()
        token = security.create_access_token(user_id=person["id"], username=name, permissions=[])
        return {"Authorization": "Bearer " + token}

    headers = _login("draft-owner")
    res = client.post("/api/admin/ai-delegation", headers=headers)
    assert res.status_code == 200
    agent = {"Authorization": "Bearer "+res.json()["token"]}
    return client, headers, agent, _login


def test_web_draft_review(ai_user):
    """验证本人审批、委托权限、失败回滚、过期及入队后的重复确认。"""
    from taskhub_server.app import iam
    client, owner, agent, login = ai_user
    create = "/api/agent/v1/drafts"
    body = {"job": "feishu_query_records", "payload": {"filter": "示例"}}
    assert client.post(ENDPOINT, headers=agent, json=body).status_code == 401
    assert client.post(create, headers=owner, json=body).status_code == 401
    assert client.get("/api/agent/v1/query/apps", headers=agent).status_code == 200
    key = client.post(create, headers=agent, json=body).json()["draft_id"]
    assert client.post(create, headers=agent, json=body).json()["draft_id"] == key
    url = "/api/admin/ai-drafts/" + key
    view = {"action": "preview"}
    assert client.post(url, json=view, headers=login("another-owner")).status_code == 404
    assert client.post(url, json=view, headers=login("viewer-ai", iam.ROLE_VIEWER)).status_code == 403
    preview = client.post(url, json=view, headers=owner).json()
    assert preview["filter"] == "示例"
    confirm = {"action": "confirm", "preview": preview}
    assert client.post(url, json=dict(confirm, preview=dict(preview, filter="改动")), headers=owner).status_code == 409
    db = client.app.state.db
    for enabled, code in [(0, 400), (1, 200)]:
        with db.lock:
            db.conn.execute("UPDATE apps SET enabled=? WHERE job_name=?", (enabled, body["job"]))
            db.conn.commit()
        result = client.post(url, json=confirm, headers=owner)
        assert result.status_code == code, result.text
    tid = result.json()["task_id"]
    assert client.post(url, json=confirm, headers=owner).json()["task_id"] == tid
    assert client.post(create, headers=agent, json=body).json()["task_id"] == tid
    assert client.get("/api/agent/v1/query/dispatch-tasks", params={"task_id":tid}, headers=agent).json()["items"][0]["task_id"] == tid
    claim = _take(client, "box-ai").json()
    _ack(client, claim, ok=True, result={"ok": True, "items": [], "total": 0})
    detail = client.get("/api/agent/v1/query/dispatch-tasks", params={"task_id":tid}, headers=agent).json()["items"][0]
    assert detail["matched_records"] == 0 and "payload" not in detail
    body["payload"]["filter"] = "另一条"
    other = client.post(create, headers=agent, json=body).json()["draft_id"]
    with db.lock:
        db.conn.execute("UPDATE agent_drafts SET created=0 WHERE draft_id=?", (other,))
        db.conn.commit()
        assert db.conn.execute("SELECT COUNT(*) FROM dispatch_tasks").fetchone()[0] == 1
    assert client.post("/api/admin/ai-drafts/"+other, json=view, headers=owner).status_code == 410
    # 重放确认只读回执，归档后仍按本人隔离。
    events = client.get(url+"/events", headers=owner).json()["items"]
    assert [e["event_type"] for e in events] == ["CREATED", "CONFIRMED"]
    assert client.get(url+"/events", headers=login("audit-other")).status_code == 404
    assert client.post(create, headers=agent, json=body).status_code == 200
    history = client.get("/api/admin/ai-drafts/"+other+"/events", headers=owner).json()["items"]
    assert history[-1]["event_type"] == "EXPIRED"


def test_ai_concurrent_confirm(ai_user):
    """两个窗口同时确认同一草稿，只能创建一条任务。撤销用户后委托立即失效。"""
    from concurrent.futures import ThreadPoolExecutor  # 模拟两个重叠的 HTTP 请求。
    from threading import Barrier  # 令两个请求同时离开等待点，增加竞争覆盖。

    client, owner, agent, login = ai_user
    body = {"job": "feishu_query_records", "payload": {"filter": "并发筛选"}}
    key = client.post("/api/agent/v1/drafts", headers=agent, json=body).json()["draft_id"]
    url = "/api/admin/ai-drafts/" + key
    preview = client.post(url, headers=owner, json={"action": "preview"}).json()
    other = login("second-approver")
    assert client.post(url, headers=other, json={"action":"confirm","preview":preview}).status_code == 404
    barrier = Barrier(2)

    def _confirm():
        barrier.wait(timeout=5)
        return client.post(url, headers=owner, json={"action":"confirm","preview":preview}).json()["task_id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(_confirm), pool.submit(_confirm)
        assert first.result() == second.result()
    db = client.app.state.db
    with db.lock:
        assert db.conn.execute("SELECT COUNT(*) FROM dispatch_tasks").fetchone()[0] == 1
        db.conn.execute("UPDATE admin_users SET enabled=0 WHERE id=?", (preview["user_id"],))
        db.conn.commit()
    assert client.get("/api/agent/v1/query/apps", headers=agent).status_code == 403


def test_ai_release_and_session(ai_user, monkeypatch, tmp_path):
    """不同用户不能共用历史。续期只换本人的委托，审批后只由匹配插件版本的设备领取。"""
    import json  # 读取临时连接，断言跨用户续期被拒绝。
    from scripts import start_dsh
    from taskhub_server.app.routers import plugins

    client, owner, agent, login = ai_user
    origin = "http://localhost"
    other = client.post("/api/admin/ai-delegation", headers=login("another-ai")).json()["token"]
    token = agent["Authorization"].split()[1]

    def _get(url, **kw):
        assert kw["allow_redirects"] is False
        return client.get(url.removeprefix(origin), headers=kw["headers"])

    monkeypatch.setattr(start_dsh.requests, "get", _get)
    identity = start_dsh._identity(origin, token)
    assert identity != start_dsh._identity(origin, other)
    connection = tmp_path / "connection.json"
    for supplied in (other, token):
        actions = iter(["r", None])

        def _input(prompt):
            if next(actions) is None:
                raise EOFError
            return "r"

        monkeypatch.setattr("builtins.input", _input)
        monkeypatch.setattr(start_dsh.getpass, "getpass", lambda _: supplied)
        start_dsh._renew(origin, identity, connection)
        assert connection.exists() == (supplied == token)
    assert json.loads(connection.read_text("utf8"))["origin"] == origin
    job = "feishu_query_records"
    release = {"id": job, "version": "1.0", "device": "good"}
    monkeypatch.setattr(plugins, "ready", lambda device=None: [release] if device in (None, "good") else [])
    draft = client.post("/api/agent/v1/drafts?app_version=1.0&skill_version=2.0",
                        json={"job":job,"payload":{"filter":"版本验证"}},headers=agent).json()
    url = "/api/admin/ai-drafts/" + draft["draft_id"]
    preview = client.post(url, json={"action":"preview"}, headers=owner).json()
    assert preview["versions"]["skill"] == "2.0"
    confirm = {"action":"confirm","preview":preview}
    release["version"] = "1.1"
    assert client.post(url, json=confirm, headers=owner).status_code == 409
    release["version"] = "1.0"
    assert client.post(url, json=confirm, headers=owner).status_code == 200
    assert _take(client, "wrong").status_code == 204
    assert _take(client, "good").json()["payload"]["_plugin_version"] == "1.0"


@pytest.mark.parametrize("change", [None, {"记录id":"recB"}, {"销售店铺":"其他"}, {"销售渠道":"天猫"},
                                    {"上架状态":"已上架"}, {"价格": 1}, {"商品ID":"112"}])
def test_ai_prepare_publish(ai_user, same_name_shops, change):
    """同名店铺按渠道隔离，普通确认不能触发发布，派生子任务只使用模拟回执。"""
    client, owner, agent, login = ai_user
    body = {"job": "feishu_prepare_product", "payload": {"record_id": "recExample"}}
    result = client.post("/api/agent/v1/drafts", headers=agent, json=body)
    assert result.status_code == 200, result.text
    key = result.json()["draft_id"]
    url = "/api/admin/ai-drafts/" + key
    check = client.post(url, json={"action":"preflight"}, headers=owner).json()
    assert check["preflight_id"] == client.post(url, json={"action":"preflight"}, headers=owner).json()["preflight_id"]
    product = {"记录id":"recExample", "销售渠道":"抖音", "销售店铺":"测试旗舰店",
               "上架状态":"待上架", "价格":99, "规格模板_list":{"黑":{"价格":99},"白":{"价格":"105.50"}}, "上架属性":{"颜色":"黑"}}
    first = _take(client, "box-a").json()
    assert first["task_id"] == check["preflight_id"]
    _ack(client, first, ok=True, result={"task_param": product})
    preview = client.post(url, json={"action":"preview"}, headers=owner).json()
    assert preview["product"]["价格"] == 99
    assert preview["product"]["规格价格范围"] == "99 至 105.50"
    targets = preview.pop("targets")
    target = next(t for t in targets if t["shop_key"] == "dy-test")
    confirm = {"action":"confirm", "preview":preview, "target":target}
    assert client.post(url, json=confirm, headers=owner).status_code == 409
    confirm["action"] = "publish"
    result = client.post(url, json=confirm, headers=owner)
    assert result.status_code == 200, result.text
    claim = _take(client, "box-a").json()
    assert claim["payload"]["source"]["record_id"] == "recExample"
    assert client.post(url, json=confirm, headers=owner).json()["task_id"] == claim["task_id"]
    changed = dict(confirm, target=dict(target, shop_key="another"))
    assert client.post(url, json=changed, headers=owner).status_code == 409
    done = _ack(client, claim, ok=True, result={"task_param": dict(product, **(change or {}))})
    if not change:
        events = client.get(url+"/events", headers=owner).json()["items"]
        assert [e["event_type"] for e in events] == ["CREATED", "PREFLIGHT_STARTED", "CONFIRMED", "PUBLISH_CREATED"]
        db = client.app.state.db
        with db.lock:
            db.conn.execute("UPDATE agent_drafts SET created=created-1800001 WHERE draft_id=?", (key,))
            db.conn.commit()
        owner = login("second-operator")
        new_token = client.post("/api/admin/ai-delegation", headers=owner).json()["token"]
        again = client.post("/api/agent/v1/drafts", headers={"Authorization":"Bearer "+new_token}, json=body).json()["draft_id"]
        other_url = "/api/admin/ai-drafts/"+again
        client.post(other_url, json={"action":"preflight"}, headers=owner)
        # 仅领取只读预检，正式上架子任务留在队列。
        with db.lock:
            db.conn.execute("UPDATE dispatch_tasks SET priority=100 WHERE job='feishu_prepare_product'")
            db.conn.commit()
        other_claim = _take(client, "box-b").json()
        assert other_claim["job"] == "feishu_prepare_product"
        _ack(client, other_claim, ok=True, result={"task_param":product})
        other = client.post(other_url, json={"action":"preview"}, headers=owner).json()
        other.pop("targets")
        assert client.post(other_url, json=dict(confirm, preview=other), headers=owner).status_code == 409
    if change:
        assert done["status"] == "失败" and not done["payload"].get("downstream_task_id")
        assert client.app.state.db.conn.execute("SELECT COUNT(*) FROM dispatch_tasks WHERE job='doudian_publish'").fetchone()[0] == 0
        # 失败的审批只能查看历史，再次申请必须生成新的预检，旧节点不能和新审批同时派发。
        fresh = client.post("/api/agent/v1/drafts", headers=agent, json=body).json()
        assert fresh["draft_id"] != key and not fresh["task_id"]
        for action in ("requeue", "run-now"):
            assert client.post(f"{ENDPOINT}/{claim['task_id']}/{action}", headers=owner).status_code == 409
        return
    child = client.get(ENDPOINT+"/"+done["payload"]["downstream_task_id"], headers=owner).json()
    assert child["job"] == "doudian_publish" and child["shop_key"] == "dy-test"
    assert client.put(ENDPOINT+"/"+child["task_id"]+"/payload",headers=owner,json={"payload":{}}).status_code == 409
    # 正式链路按 product_steps 清除旧试跑字段，抖店入口默认正式执行，不能强制重发。
    assert child["payload"].get("do_submit", True) is True
    assert "force_republish" not in child["payload"]
    detail = client.get("/api/agent/v1/query/dispatch-tasks", params={"task_id":claim["task_id"]}, headers=agent)
    assert detail.json()["items"][0]["downstream_task_id"] == child["task_id"]
    # 直接修改临时库模拟审批后管理员停用。即使排队快照仍有效，也不能发给设备。
    for table in ("shops", "shop_accounts"):
        with db.lock:
            db.conn.execute(f"UPDATE {table} SET enabled=0")
            db.conn.commit()
        assert _take(client, "box-a").status_code == 204
        with db.lock:
            db.conn.execute(f"UPDATE {table} SET enabled=1")
            db.conn.commit()
    submitted = _take(client, "box-a").json()
    assert submitted["task_id"] == child["task_id"]
    _ack(client, submitted, ok=True, result={"ok": True})
    for action in ("requeue", "run-now"):
        assert client.post(f"{ENDPOINT}/{child['task_id']}/{action}", headers=owner).status_code == 409
    with db.lock:
        for action in ("resume", "run_now"):
            store.batch_dispatch(db.conn, action=action, task_ids=[child["task_id"]])
            db.conn.commit()
    assert _take(client, "box-a").status_code == 204


@pytest.mark.parametrize("lost", [False, True])
def test_local_ai_draft(ai_user, monkeypatch, lost):
    """网关提交后响应丢失，第二次终端审批只读取原任务编号。"""
    from scripts import confirm_draft as cli
    client, owner, agent, _ = ai_user
    task = {"job": "feishu_query_records", "payload": {"filter": "示例条件"}}
    key = client.post("/api/agent/v1/drafts", headers=agent, json=task).json()["draft_id"]
    calls = []

    def _send(url, **kw):
        assert not kw["allow_redirects"]
        assert url == "http://localhost/api/admin/ai-drafts/"+key
        response = client.post(url.removeprefix("http://localhost"), json=kw["json"], headers=kw["headers"])
        if kw["json"]["action"] == "confirm":
            calls.append(response.json()["task_id"])
            if lost:
                raise cli.requests.Timeout()
        return response

    monkeypatch.setattr(cli.requests, "post", _send)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: owner["Authorization"][7:])
    monkeypatch.setattr("builtins.input", lambda _: "")
    cli._confirm(key, "http://localhost")
    assert not calls
    monkeypatch.setattr("builtins.input", lambda _: key[-8:])
    if lost:
        with pytest.raises(cli.requests.Timeout):
            cli._confirm(key, "http://localhost")
    else:
        cli._confirm(key, "http://localhost")
    cli._confirm(key, "http://localhost")
    assert len(calls) == 1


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


def _workflow_id(db, task_id):
    """从工作流成员表取归属，验证的不只是响应中展示的关联字段。"""
    with db.lock:
        row = db.conn.execute("SELECT workflow_id FROM workflow_members WHERE task_id = ?", (task_id,)).fetchone()
    assert row is not None
    return row["workflow_id"]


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
        assert store.get_app_by_job(db.conn, "pdd_daily_plan")["default_payload"]["fanout"]["job"] == "pdd_daily_unit"
        assert store.get_app_by_job(db.conn, "pdd_daily_unit")["max_concurrency"] == 3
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
    # 同一台设备的浏览器任务互斥。每次确认采集后，由另一台设备立即领走同步任务。
    seen, sync_types, sync_claims = [], {}, []
    for index in range(2):
        child = _take(client, "box-a").json()
        if index == 0:
            assert _take(client, "box-a").status_code == 204
        assert child["job"] == "pdd_daily_unit"
        assert child["report_result"] is True
        assert child["payload"]["item"] in items
        assert "fanout" not in child["payload"]
        assert child["payload"]["shop_info"]["shop_key"] == "SHOP-A"
        account = child["payload"]["shop_info"]["accounts"][0]
        assert account["account_name"] == "pdd员工" and account["password"] == "mock-password"
        seen.append(child["task_id"])
        item = child["payload"]["item"]
        unit_done = _ack(client, child, ok=True, result={
            "ok": True, "status": "成功", "shop_id": item["shop_id"], "run_id": "RUN-1",
            "run_date": "2026-12-27", "data_type": item["data_type"],
        })
        assert unit_done["status"] == "成功", unit_done.get("error") or unit_done
        sync_children = unit_done["payload"]["downstream_task_ids"]
        assert len(sync_children) == 1
        (sync_tid,) = sync_children.values()
        sync_types[sync_tid] = item["data_type"]
        sync_claims.append(_take(client, "box-b").json())
    assert set(seen) == set(children.values())

    assert {claim["task_id"] for claim in sync_claims} == set(sync_types)
    for sync in sync_claims:
        assert sync["job"] == "pdd_daily_feishu_sync"
        assert sync["report_result"] is False
        assert sync["payload"]["data_types"] == [sync_types[sync["task_id"]]]
        assert _ack(client, sync, ok=True, result={"ok": True})["status"] == "成功"
    assert _take(client, "box-a").status_code == 204
    assert _take(client, "box-b").status_code == 204


def _pdd_daily_artifacts(client, *, sync_enabled=True, items=None):
    """建好计划和单元的测试前置；返回领单前已经到位的计划与子任务信息。"""
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="拼多多测试店", channel="拼多多", shop_key="SHOP-A")
        catalog.create_device(db.conn, device_id="box-a")
        catalog.create_account(db.conn, "SHOP-A", account_name="pdd员工", password="mock-password",
                               phone="13800000000", login_device_ids=["box-a"])
        store.update_app(db.conn, "pdd_daily_feishu_sync", enabled=sync_enabled)
        db.conn.commit()
    created = client.post(ENDPOINT, json={
        "job": "pdd_daily_plan",
        "payload": {"run_id": "RUN-SYNC", "run_date": "2026-12-27", "fanout": {"job": "pdd_daily_unit", "field": "items"}},
    })
    assert created.status_code == 200, created.text
    root = _take(client, "box-a").json()
    assert root["job"] == "pdd_daily_plan" and root["report_result"] is True
    base = {"run_id": "RUN-SYNC", "run_date": "2026-12-27", "shop_id": "SHOP-A",
            "shop_key": "SHOP-A", "shop_name": "拼多多测试店", "mall_id": "MALL-A", "device_id": "box-a"}
    if items is None:
        items = [{**base, "unit_key": "RUN-SYNC:SHOP-A:stable_cost_detail", "data_type": "stable_cost_detail",
                  "scope": "稳定成本推广", "account_note": "pdd员工"}]
    done = _ack(client, root, ok=True, result={"ok": True, "items": items})
    assert done["status"] == "成功", done.get("error") or done
    claims = [_take(client, "box-a").json() for _ in items]
    assert all(claim["job"] == "pdd_daily_unit" and claim["report_result"] is True for claim in claims)
    return db, root, done, items, claims


def test_pdd_daily_unit_success_spawns_minimal_linked_sync_even_for_empty_snapshot(hub):
    """空快照也要同步清旧行；派生任务只带定位信息、同工作流，且重复 ACK 不再创建。"""
    client, _ = hub
    db, root, plan_done, items, claims = _pdd_daily_artifacts(client)
    unit = claims[0]
    item = items[0]
    # status 是“无数据”而非“成功”也可以；是否派生只取决于完整采集回执 ok=True。
    done = _ack(client, unit, ok=True, result={
        "ok": True, "status": "空数据（已完成）", "shop_id": "SHOP-A", "run_id": "RUN-SYNC",
        "run_date": "2026-12-27", "data_type": "stable_cost_detail", "rows": [], "secret_echo": "不能泄露",
    })
    assert done["status"] == "成功", done.get("error") or done
    children = done["payload"]["downstream_task_ids"]
    assert list(children) == ["pdd_daily_feishu_sync#1"]
    sync_id = children["pdd_daily_feishu_sync#1"]
    repeated = _ack(client, unit, ok=True, result={"ok": True, "status": "重复确认"})
    assert repeated["status"] == "成功" and repeated["payload"]["downstream_task_ids"] == children
    assert client.get(ENDPOINT).json()["total"] == 3

    sync = _take(client, "other").json()
    assert sync["task_id"] == sync_id and sync["job"] == "pdd_daily_feishu_sync"
    workflow_id = _workflow_id(db, root["task_id"])
    assert workflow_id.startswith("wf-")
    assert _workflow_id(db, unit["task_id"]) == workflow_id
    assert _workflow_id(db, sync_id) == workflow_id
    assert sync["report_result"] is False
    payload = sync["payload"]
    assert payload["task_id"] == sync_id and payload["task_id"] != unit["run_id"]
    assert payload["shop_id"] == payload["shop_key"] == "SHOP-A"
    assert payload["run_id"] == "RUN-SYNC" and payload["run_date"] == "2026-12-27"
    assert payload["data_types"] == ["stable_cost_detail"]
    assert payload["upstream_task_id"] == unit["task_id"]
    assert payload["unit_key"] == item["unit_key"] and payload["shop_name"] == "拼多多测试店"
    for forbidden in ("shop_info", "accounts", "password", "secret_echo", "rows", "item"):
        assert forbidden not in payload
    assert "mock-password" not in str(sync)

    finished = _ack(client, sync, ok=True, result={"ok": True})
    assert finished["status"] == "成功"
    group = client.get(ENDPOINT, params={"grouped": True, "q": workflow_id}).json()
    assert group["total"] == 1 and len(group["items"]) == 3
    assert _take(client, "other").status_code == 204


@pytest.mark.parametrize("outcome,error_part", [
    ({"ok": False, "error": "采集失败"}, ""),
    ({"ok": True, "skipped": True, "error": "门店已关闭"}, ""),
    ({"ok": True, "status": "成功", "result": {"ok": False}}, "采集回执未确认成功"),
    ({"ok": True, "status": "成功", "result": {"ok": True, "data_type": "product_summary"}}, "data_type 与任务不一致"),
    ({"ok": True, "status": "成功", "result": {"ok": True, "run_date": "2026-12-28"}}, "run_date 与任务不一致"),
    ({"ok": True, "status": "成功", "result": {"ok": True, "shop_id": "SHOP-B"}}, "shop_id 与任务不一致"),
])
def test_pdd_daily_unit_without_confirmed_matching_success_never_spawns_sync(hub, outcome, error_part):
    """采集失败、跳过或回执契约不一致都不能把未知结果同步到飞书。"""
    client, _ = hub
    db, _, _, _, claims = _pdd_daily_artifacts(client)
    unit = claims[0]
    result = {"ok": True, "status": "成功"}
    skipped = False
    if "error" in outcome:
        result = None
    if "result" in outcome:
        result.update(outcome["result"])
    if "skipped" in outcome:
        skipped = outcome["skipped"]
    extra = {"error": outcome["error"]} if "error" in outcome else {}
    done = _ack(client, unit, ok=outcome["ok"], result=result, skipped=skipped, **extra)
    assert "payload" in done and done["status"] != "成功", done
    assert not done["payload"].get("downstream_task_ids")
    if error_part:
        assert error_part in (done.get("error") or "")
    assert client.get(ENDPOINT).json()["total"] == 2
    assert _take(client, "box-a").status_code == 204
    with db.lock:
        assert db.conn.execute("SELECT COUNT(*) FROM dispatch_tasks WHERE job='pdd_daily_feishu_sync'").fetchone()[0] == 0


def test_pdd_daily_disabled_sync_rolls_back_then_resume_retry_spawns_once(hub):
    """同步应用停用时单元记为失败且不留下同步任务；启用后重跑该单元只派生一次。"""
    client, _ = hub
    db, root, _, items, claims = _pdd_daily_artifacts(client, sync_enabled=False)
    unit = claims[0]
    receipt = {"ok": True, "status": "成功", "shop_id": "SHOP-A", "run_id": "RUN-SYNC",
               "run_date": "2026-12-27", "data_type": "stable_cost_detail"}
    failed = _ack(client, unit, ok=True, result=receipt)
    assert failed["status"] == "失败"
    assert "下游生成失败" in failed["error"] and "未启用或不存在" in failed["error"]
    assert not failed["payload"].get("downstream_task_ids")
    assert client.get(ENDPOINT).json()["total"] == 2
    with db.lock:
        assert db.conn.execute("SELECT COUNT(*) FROM dispatch_tasks WHERE job='pdd_daily_feishu_sync'").fetchone()[0] == 0
        store.update_app(db.conn, "pdd_daily_feishu_sync", enabled=True)
        db.conn.commit()

    workflow_id = _workflow_id(db, root["task_id"])
    resumed = client.post(ENDPOINT + "/batch", json={"action": "resume", "workflow_id": workflow_id}).json()
    assert resumed["ok_ids"] == [unit["task_id"]]
    retried = _take(client, "box-a").json()
    assert retried["task_id"] == unit["task_id"] and retried["job"] == "pdd_daily_unit"
    succeeded = _ack(client, retried, ok=True, result=receipt)
    assert succeeded["status"] == "成功", succeeded.get("error") or succeeded
    children = succeeded["payload"]["downstream_task_ids"]
    sync_id = children["pdd_daily_feishu_sync#1"]
    assert children == _ack(client, retried, ok=True, result=receipt)["payload"]["downstream_task_ids"]
    assert client.get(ENDPOINT).json()["total"] == 3
    sync = _take(client, "box-a").json()
    assert sync["task_id"] == sync_id and _workflow_id(db, sync_id) == workflow_id
    assert sync["payload"]["data_types"] == [items[0]["data_type"]]
    assert "shop_info" not in sync["payload"]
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


def test_agent_revoke_and_replace(ai_user):
    """同一用户换发时旧授权失效，旧授权也不能撤销新授权。"""
    client, owner, old, _ = ai_user
    fresh = client.post("/api/admin/ai-delegation", headers=owner).json()["token"]
    new = {"Authorization": "Bearer " + fresh}
    route = "/api/agent/v1/"
    assert client.post(route+"disconnect", headers=old).status_code == 401
    assert client.get(route+"identity", headers=new).status_code == 200
    assert client.post(route+"disconnect", headers=new).status_code == 200
    assert client.get(route+"identity", headers=new).status_code == 401


def test_formal_timeout_requires_verification(hub):
    """正式发布设备失联不代表平台没收到，禁用所有会交给第二台设备的自动重试。"""
    client, clock = hub
    tid = client.post(ENDPOINT, json={"job":"doudian_publish"}).json()["task_id"]
    assert _take(client, "box-a").json()["task_id"] == tid
    clock[0] += timedelta(days=1)
    assert _take(client, "box-b").status_code == 204
    detail = client.get(f"{ENDPOINT}/{tid}").json()
    assert detail["status"] == "失败" and "结果未知" in detail["error"]
    assert client.post(f"{ENDPOINT}/{tid}/requeue").status_code == 409


def test_task_and_run_return_actual_execution_timing(hub):
    client, _ = hub
    # 计时测试需要同一任务执行两次，明确使用试跑；正式发布成功后不再允许重启。
    response = client.post(ENDPOINT, json={"job": "doudian_publish", "payload": {"do_submit": False}})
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
    from taskhub_feishu.bitable import BitableClient  # 复用真实分页逻辑，仅替换网络层。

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
    assert task.status_code == 404
    assert client.delete(shops + "/" + row["shop_key"]).status_code in (200,204)
    assert "新渠道" in {i["name"] for i in client.get(endpoint).json()["items"]}


def test_doudian_publish_modes_shared_by_workers(same_name_shops, monkeypatch):
    """用临时网关验证两台设备、后台和 CLI 看到同一份状态，不连接外网。"""
    from domains.doudian_publishing import auto# 使用真实选路函数，仅替换 HTTP 传输。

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
    assert auto.browser_mode("测试旗舰店")
    auto.set_browser_mode("测试旗舰店", False)
    assert not auto.browser_mode("测试旗舰店") and auto.browser_mode("另一店")
    auto.set_browser_mode("测试旗舰店", True, automatic=True)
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


@pytest.mark.parametrize("has_review", [False, True])
def test_installed_publish_routes_review_on_same_device(hub, has_review):
    """设备缺少审核入口时保留同步核验，完整安装时继续派生审核任务。"""
    client, _ = hub
    jobs = ["doudian_publish"]
    if has_review:
        jobs.append("doudian_publish_check")
    db = client.app.state.db
    with db.lock:
        catalog.heartbeat_rpa(db.conn, "box-a", meta={"installed_jobs": jobs})
        db.conn.commit()
    assert client.post(ENDPOINT, json={"job": "doudian_publish"}).is_success
    claim = _take(client, "box-a").json()
    assert claim["defer_doudian_review"] is has_review


@pytest.mark.parametrize("case", ["normal", "empty", "bad_record", "changed", "old_worker", "submit"])
def test_product_query_workflow(hub, case):
    """独立设备只拿各自所需的字段。查询重放、跨店变更和坏记录均不能造成额外提交。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="示例", channel="抖音", shop_key="dy")
        for device in ("query", "prep", "pub"):
            catalog.create_device(db.conn, device_id=device)
        catalog.create_account(db.conn, "dy", account_name="员工", password="mock-password",
                               phone="13800000000", login_device_ids=["pub"])
        db.conn.commit()
    request = {"job": "doudian_publish", "shop_key": "dy", "assign_device": True,
               "device_ids": ["pub"], "prepare_device_ids": ["prep"],
               "product_query": {"device_ids": ["query"], "filter": "筛选", "submit": case == "submit"}}
    created = client.post(ENDPOINT, json=request)
    assert created.status_code == 200, created.text
    assert _take(client, "pub").status_code == 204
    query = _take(client, "query").json()
    assert query["job"] == "feishu_query_records"
    assert not {"shop_info", "_publish_plan"} & query["payload"].keys()
    rows = [] if case == "empty" else [{"record_id": "recOne"}]
    if case == "bad_record":
        rows.append({"record_id": "invalid"})
    result = {"items": rows, "total": len(rows)}
    if case != "old_worker":
        result["product_scope"] = query["payload"]["product_scope"]
    done = _ack(client, query, ok=True, result=result)
    if case in ("bad_record", "empty", "old_worker"):
        assert done["status"] == ("成功" if case == "empty" else "失败"), done
        assert _take(client, "prep").status_code == 204
        return
    assert done["status"] == "成功", done
    _ack(client, query, ok=True, result=result)
    prep = _take(client, "prep").json()
    assert prep["job"] == "feishu_prepare_product"
    assert prep["payload"]["source"]["record_id"] == "recOne"
    assert not {"shop_info", "_downstream_config"} & prep["payload"].keys()
    product = {"记录id": "recOne", "销售渠道": "抖音", "上架状态": "待上架",
               "销售店铺": "其他" if case == "changed" else "示例_抖音"}
    prepared = _ack(client, prep, ok=True, result={"task_param": product})
    assert _take(client, "prep").status_code == 204
    if case == "changed":
        assert prepared["status"] == "失败"
        assert _take(client, "pub").status_code == 204
        return
    assert prepared["status"] == "成功", prepared
    publish = _take(client, "pub").json()
    assert publish["job"] == "doudian_publish"
    assert publish["payload"]["do_submit"] is (case == "submit")
    assert publish["payload"]["prepared_upstream_task_id"] == prep["task_id"]
    assert client.post(ENDPOINT, json=request).json()["task_id"] == query["task_id"]
    if case == "submit":
        receipt = {"product_id": "123", "record_id": "recOne", "product": product, "shop": "示例"}
        submitted = _ack(client, publish, ok=True, result={"pending_review": receipt})
        child = client.get(ENDPOINT + "/" + submitted["payload"]["downstream_task_id"]).json()
        assert child["job"] == "doudian_publish_check" and child["device_ids"] == ["pub"]
        assert client.post(ENDPOINT, json=request).json()["task_id"] == query["task_id"]


@pytest.mark.parametrize("job,channel", [("pdd_publish", "拼多多"), ("tmall_publish", "天猫")])
@pytest.mark.parametrize("submit", [False, True])
def test_platform_query_dispatch(hub, job, channel, submit):
    """各平台共用准备产物，但正式与非正式提交参数、任务收尾由平台分别定义。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="示例", channel=channel, shop_key="shop")
        for device in ("data", "pub"):
            catalog.create_device(db.conn, device_id=device)
        catalog.create_account(db.conn, "shop", account_name="员工", password="mock-password",
                               phone="13800000000", login_device_ids=["pub"])
        db.conn.commit()
    body = {"job": job, "shop_key": "shop", "product_query": {
        "device_ids": ["data"], "filter": "示例", "submit": submit}, "prepare_device_ids": ["data"]}
    created = client.post(ENDPOINT, json=body)
    assert created.status_code == 200, created.text
    query = _take(client, "data").json()
    scope = {"shop": "示例", "channel": channel}
    assert query["payload"]["product_scope"] == scope
    _ack(client, query, ok=True, result={"items": [{"record_id": "recA"}], "total": 1, "product_scope": scope})
    prep = _take(client, "data").json()
    assert prep["job"] == "feishu_prepare_product" and "shop_info" not in prep["payload"]
    product = {"记录id": "recA", "销售渠道": channel, "销售店铺": "示例", "上架状态": "待上架"}
    done = _ack(client, prep, ok=True, result={"task_param": product})
    assert done["status"] == "成功", done.get("error")
    claim = _take(client, "pub").json()
    assert claim["job"] == job and not claim["defer_doudian_review"]
    payload = claim["payload"]
    assert payload["task_param"] == product
    if job == "pdd_publish":
        assert payload["do_submit"] is submit and payload["dry_run"] is not submit
    else:
        assert payload["submit_mode"] == ("formal" if submit else "warehouse_draft")
    if not submit:
        assert payload["update_feishu"] is False and payload["write_db"] is False
    _ack(client, claim, ok=True, result={"report": {"ok": True}})
    assert _take(client, "pub").status_code == 204


@pytest.mark.parametrize("has_page", [False, True])
def test_kwai_optional_page_installation(hub, has_page):
    """只有设备安装了分页节点时才允许首页拆页，否则整批由首页任务执行。"""
    client, _ = hub
    db = client.app.state.db
    jobs = ["kwaixiaodian_video_collect"]
    if has_page:
        jobs.append("kwaixiaodian_video_page")
    with db.lock:
        catalog.create_shop(db.conn, name="快手测试店", channel="快手", shop_key="ks")
        catalog.create_account(db.conn, "ks", account_name="员工", password="mock", phone="13800000000")
        catalog.heartbeat_rpa(db.conn, "box-a", meta={"installed_jobs": jobs})
        db.conn.commit()
    assert client.post(ENDPOINT, json={"job": jobs[0], "shop_key": "ks"}).is_success
    assert _take(client, "box-a").json()["payload"]["_paginate"] is has_page


def test_query_plan_edit_is_scoped(hub):
    """管理页面只能更改筛选条件，不能用编辑普通参数覆盖提交模式或跨店改派。"""
    client, _ = hub
    db = client.app.state.db
    with db.lock:
        catalog.create_shop(db.conn, name="示例", channel="抖音", shop_key="dy")
        db.conn.commit()
    request = {"job": "doudian_publish", "shop_key": "dy", "product_query": {"filter": "旧", "submit": 1}}
    assert client.post(ENDPOINT, json=request).status_code == 422
    request["product_query"]["submit"] = False
    row = client.post(ENDPOINT, json=request).json()
    url = ENDPOINT + "/" + row["task_id"] + "/payload"
    assert client.put(url, json={"payload": {"filter": "新", "_publish_plan": {"submit": True}}}).status_code == 400
    result = client.put(url, json={"payload": {"filter": "新"}}).json()["payload"]
    assert result["filter"] == "新" and result["_publish_plan"]["submit"] is False
    assert result["product_scope"] == {"shop": "示例", "channel": "抖音"}


def test_snapshot_edge_rolls_back_after_child_insert(hub, monkeypatch):
    """关联工作流失败时，保存点必须连同已插入的下游一起回滚。"""
    client, _ = hub
    db, _, _, _, claims = _pdd_daily_artifacts(client)

    def reject_link(*args):
        raise ValueError("模拟工作流关联失败")

    monkeypatch.setattr(store, "_link_workflow", reject_link)
    failed = _ack(client, claims[0], ok=True, result={"ok": True})
    assert failed["status"] == "失败" and "模拟工作流关联失败" in failed["error"]
    assert not failed["payload"].get("downstream_task_ids")
    with db.lock:
        assert db.conn.execute("SELECT COUNT(*) FROM dispatch_tasks").fetchone()[0] == 2


def test_snapshot_edges_require_safe_terminal():
    """不同任务名可复用同一快照协议，禁止循环、携带账号和未知映射。"""
    from taskhub_contracts.collection_jobs import _success_rules
    from taskhub_contracts.snapshot import _snapshot_payload

    edge = {"job": "sink", "mapping": "snapshot", "data_types": ["orders"]}
    source = {"routing": "item_shop", "on_success": edge}
    sink = {"shop_credentials": False}
    rules = _success_rules({"source": source, "sink": sink})
    item = {"shop_id": "A", "run_id": "batch", "run_date": "2026-12-28", "data_type": "orders"}
    payload = _snapshot_payload(rules["source"], {"task_id": "t", "shop_key": "A"},
                                {"item": item}, {"ok": True, "job": "other", "accounts": ["ignored"]})
    assert payload == {"shop_id": "A", "shop_key": "A", "run_id": "batch", "run_date": "2026-12-28",
                       "data_types": ["orders"], "upstream_task_id": "t"}
    for change in ({"job": "missing"}, {"job": "source"}, {"data_types": []}, {"mapping": "unknown"}):
        with pytest.raises(ValueError):
            _success_rules({"source": {**source, "on_success": {**edge, **change}}, "sink": sink})
    for unsafe in ({}, {"shop_credentials": True}, {**sink, "on_success": edge}, {**sink, "fanout": {}}):
        with pytest.raises(ValueError):
            _success_rules({"source": source, "sink": unsafe})


def test_app_catalog_exposes_only_form_metadata(hub):
    """目录可在注册前展示表单。过滤已启用应用时仍保留能力声明，不下发运行配置。"""
    client, _ = hub
    data = client.get("/api/admin/apps").json()
    catalog = data["form_catalog"]
    assert data["items"] and catalog == client.get("/api/admin/apps?enabled_only=true").json()["form_catalog"]
    assert catalog["live_downgrade"] == ["doudian_publish"]
    assert catalog["downgrade_channels"] == {"doudian_publish": "抖音", "tmall_publish": "天猫", "pdd_publish": "拼多多"}
    jobs = catalog["jobs"]
    assert jobs["tmall_publish"]["prepare"] == catalog["prepare"]
    assert jobs["feishu_query_records"]["split_key"] == "record_id"
    assert jobs["feishu_kwai_video_sync"]["no_account"]
    assert jobs["kwaixiaodian_video_collect"]["managed_children"]
    assert all("defaults" not in rule and "env_packages" not in rule for rule in jobs.values())
    assert all(set(field) == {"key", "label", "type"} for spec in jobs.values() for field in spec.get("fields", []))


def test_reject_invalid_form_fields():
    """业务表单不能覆盖权限、注入内部调度字段或提供可执行控件。"""
    from taskhub_contracts.forms import _validate_forms

    field = {"key": "name", "label": "名称", "type": "text"}
    for spec in ({"publish": True}, {"fields": [field, field]}, {"fields": [{**field, "type": "script"}]},
                 {"fields": [{**field, "key": "_downstream_config"}]}, {"fields": [{**field, "default": "x"}]}):
        with pytest.raises(ValueError):
            _validate_forms({"example": spec})


def test_platform_hold_across_workers(same_name_shops, monkeypatch):
    """平台禁令仅暂停对应抖店，保留原错误，管理员核实后才允许恢复。"""
    from applications.doudian_publish.src import publish as job
    from unittest.mock import Mock  # 捕获上报日志，不写真实任务。

    client = same_name_shops
    path = "/api/admin/settings/doudian-publish-modes"
    class Worker:
        def _call(self, method, url, params=None, body=None):
            response = client.request(method, url, params=params, json=body)
            response.raise_for_status()
            return response.json()

    monkeypatch.setattr(job.auto, "_mode_client", Worker)
    name = "测试旗舰店"
    error = "addWithSchema: code=10013 msg=平台严禁使用非正规技术手段模拟发品"
    report = {"block": [error]}
    job._hold_prohibited_shop({"block": ["addWithSchema: code=10013 msg=品牌必填"]}, name, Mock())
    assert not job.auto.browser_mode(name)
    job._hold_prohibited_shop(report, name, Mock())
    assert report["block"][-1] == error
    with pytest.raises(job.AutoPublishError, match="暂停"):
        job.auto.browser_mode(name)
    assert client.post("/api/worker/doudian-publish-modes", json={"shop": name, "browser": True}).status_code == 409
    assert client.put(path, json={"shop": name, "browser": False}).status_code == 200
    assert not job.auto.browser_mode(name)


def test_platform_hold_gateway_failure(monkeypatch):
    """网关响应丢失时保留原报错，不能把本机暂停当成网关已确认。"""
    from applications.doudian_publish.src import publish as job
    from unittest.mock import Mock  # 模拟上报网络超时及本机标记目录。

    client, marker = Mock(), Mock()
    client._call.side_effect = TimeoutError()
    monkeypatch.setattr(job.auto, "_mode_client", lambda: client)
    monkeypatch.setattr(job.auto, "_browser_marker", marker)
    error = "addWithSchema: code=10013 msg=平台严禁使用非正规技术手段模拟发品"
    report = {"block": [error]}
    job._hold_prohibited_shop(report, "测试店", Mock())
    assert "未确认店铺暂停" in report["block"][0] and report["block"][1] == error
    marker.assert_not_called()


def test_tmall_automatic_downgrade_is_visible_in_app_management(same_name_shops):
    """天猫风控自动降级只接受单店网页操作，并写入应用管理读取的同一状态。"""
    client = same_name_shops
    apps = "/api/admin/apps"
    path = apps + "/tmall_publish"
    modes = "/api/admin/settings/publish-modes/tmall_publish"
    report = "/api/worker/publish-modes/tmall_publish"
    client.delete(path)
    created = client.post(apps, json={"job_name": "tmall_publish", "downgrade_enabled": True})
    assert created.status_code == 200
    row = client.get(modes, params={"shop": "测试旗舰店"}).json()["items"][0]
    assert row["browser"] is False

    changed = client.post(report, json={"shop": "测试旗舰店", "browser": True})
    assert changed.status_code == 200
    row = client.get(modes, params={"shop": "测试旗舰店"}).json()["items"][0]
    assert row["browser"] is True
    assert row["source"] == "automatic" and row["changed_at"]
    # 自动上报不能解除降级、批量切换或伪造平台暂停。
    for body in (
        {"shop": "测试旗舰店", "browser": False},
        {"shop": "测试旗舰店", "browser": True, "shop_ids": [row["id"]]},
        {"shop": "测试旗舰店", "browser": True, "pause": True},
        {"shop": "", "browser": True},
    ):
        assert client.post(report, json=body).status_code == 400
    assert client.post("/api/worker/publish-modes/pdd_publish",
                       json={"shop": "测试旗舰店", "browser": True}).status_code == 400

    # 关闭应用降级后迟到的自动上报要被拒绝；重新打开仍看到原自动降级记录。
    assert client.put(path, json={"downgrade_enabled": False}).status_code == 200
    assert client.post(report, json={"shop": "测试旗舰店", "browser": True}).status_code == 409
    assert client.get(modes).json() == {"enabled": False, "items": []}
    assert client.put(path, json={"downgrade_enabled": True}).status_code == 200
    row = client.get(modes, params={"shop": "测试旗舰店"}).json()["items"][0]
    assert row["browser"] is True and row["source"] == "automatic"


def test_tmall_receipt_survives_mode_change(same_name_shops):
    """设备 B 不能接管设备 A 的待核实回执，切换状态也不能重置已成功记录。"""
    client = same_name_shops
    path = "/api/worker/tmall-publish-receipt"
    def send(action, **kw):
        return client.post(path,json={"shop":"测试旗舰店","record":"rec1","mode":"formal",
                                     "owner":"设备甲","action":action,**kw}).status_code
    app = "/api/admin/apps/tmall_publish"
    client.delete(app)
    assert client.post("/api/admin/apps",json={"job_name":"tmall_publish","downgrade_enabled":True}).status_code == 200
    modes = "/api/admin/settings/publish-modes/tmall_publish"
    assert client.put(modes,json={"shop":"测试旗舰店","browser":True}).status_code == 200
    assert send("check") == 200
    assert send("reserve") == 200
    assert client.put(modes,json={"shop":"测试旗舰店","browser":False}).status_code == 200
    assert client.put(app,json={"downgrade_enabled":False}).status_code == 200
    assert send("check",owner="设备乙") == 409
    assert send("reserve",owner="设备乙") == 409
    assert send("rejected",owner="设备乙") == 409
    assert send("complete",item_id="123") == 200
    assert send("rejected") == 409
    assert send("reserve",owner="设备乙") == 409
    assert send("reserve",record="rec2") == 200
    assert send("rejected",record="rec2") == 200
    assert send("reserve",record="rec2",owner="设备乙") == 200
    assert send("reserve",shop="不存在的店") == 404
