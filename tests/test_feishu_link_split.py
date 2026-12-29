"""通过临时调度库和模拟飞书验证请求、裂变及回执丢失后的重试，不触发真实发布。"""

import sqlite3  # 用内存库实际执行回执 SQL，补足 MySQL 的时间和条件函数。
from unittest.mock import Mock  # 模拟飞书与网关的外部副作用。
from urllib.error import HTTPError  # 模拟账号不匹配时网关返回的明确拒绝。

import pytest  # 参数化测试两种渠道与失败位置。
from fastapi.testclient import TestClient  # 通过实际管理路由创建一次性任务。

from taskhub_sdk.local import list_jobs
from applications.feishu_link_split import main as split
from taskhub_server.app import catalog, store, task_logs
from taskhub_server.app.main import create_app


def test_ready_worker_only(tmp_path, monkeypatch):
    """不指定设备的裂变任务只交给配置完整且心跳有效的设备，其他任务仍能领取。"""
    from taskhub_server.app.db import Database
    from scheduler import heartbeat
    from taskhub_sdk import split_env as _split_env
    from taskhub_sdk import policies
    # 独立构造源码工程，设备状态根目录不能改变源码的配置来源。
    original = policies._workspace_root()
    folder = tmp_path / "applications" / split.JOB_NAME
    folder.mkdir(parents=True)
    (folder / "app.json").write_bytes((original / "applications" / split.JOB_NAME / "app.json").read_bytes())
    monkeypatch.setattr(policies, "_workspace_root", lambda: tmp_path)

    db = Database(tmp_path / "ready.sqlite")
    c = db.conn
    task = store.create_dispatch_task(c, job=split.JOB_NAME, payload={"record_id": "recTest"})
    other = store.create_dispatch_task(c, job="demo")
    c.commit()
    assert store.take_dispatch_task(c, device_id="old")["task_id"] == other["task_id"]
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    monkeypatch.delenv("MYSQL_COLLECTION_DATABASE", raising=False)
    for key in ("MYSQL_HOST", "MYSQL_USER", "FEISHU_APP_ID", "FEISHU_APP_SECRET",
                "DOUDIAN_FEISHU_APP_TOKEN", "TASKHUB_TOKEN"):
        monkeypatch.setenv(key, "test-only")
    assert _split_env._missing_split_settings(_split_env.os.environ) == ["MYSQL_COLLECTION_DATABASE"]
    hub = Mock()
    for ready in (False, True):
        if ready:
            (folder / ".env").write_text("MYSQL_COLLECTION_DATABASE=test_db\n" + "\n".join(
                f"{key}=test-only" for key in ("MYSQL_HOST", "MYSQL_USER", "FEISHU_APP_ID", "FEISHU_APP_SECRET",
                                              "DOUDIAN_FEISHU_APP_TOKEN", "TASKHUB_TOKEN")), encoding="utf8")
        heartbeat.send_heartbeats(hub, "worker")
        meta = hub.heartbeat_rpa.call_args.kwargs["meta"]
        assert meta["feishu_link_split_ready"] is ready and "test-only" not in str(meta)
        catalog.heartbeat_rpa(c, "worker", meta=meta)
        c.commit()
        if not ready:
            assert store.take_dispatch_task(c, device_id="worker") is None
    c.execute("UPDATE devices SET rpa_heartbeat_at=NULL WHERE device_id='worker'")
    c.commit()
    assert store.take_dispatch_task(c, device_id="worker") is None
    catalog.heartbeat_rpa(c, "other", meta=meta)
    c.commit()
    assert store.take_dispatch_task(c, device_id="other")["task_id"] == task["task_id"]
    c.close()


def test_repeat_trigger_reuses_active_and_failed_task(tmp_path, monkeypatch):
    """并发请求只入队一次，重复请求不能重启运行中的 Worker。"""
    from concurrent.futures import ThreadPoolExecutor  # 模拟飞书短时间内重发同一模板。

    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-only")
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    with TestClient(create_app(db_path=tmp_path / "repeat.sqlite")) as client:
        def trigger(payload):
            result = client.post("/api/admin/dispatch-tasks", headers={"X-Auth-Token": "test-only"},
                                 json={"job": split.JOB_NAME, "payload": payload})
            assert result.status_code == 200, result.text
            return result.json()

        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(trigger, [{"记录id": " recTest "}, {"record_id": "recTest"}] * 2))
        tid = rows[0]["task_id"]
        assert {r["task_id"] for r in rows} == {tid}
        assert sum(bool(r.get("deduplicated")) for r in rows) == 3
        db = client.app.state.db
        with db.lock:
            catalog.heartbeat_rpa(db.conn, "worker", meta={"feishu_link_split_ready": True})
            db.conn.commit()
            assert store.take_dispatch_task(db.conn, device_id="worker")["task_id"] == tid
        active = trigger({"record_id": "recTest", "extra": 1})
        assert active["deduplicated"] and active["status"] == "执行中" and not active["error"]
        with db.lock:
            db.conn.execute("UPDATE dispatch_tasks SET status='失败',error='测试失败' WHERE task_id=?", (tid,))
            db.conn.commit()
        retry = trigger({"record_id": "recTest"})
        assert retry["retried"] and retry["task_id"] == tid and retry["status"] == "排队中"
        assert not retry["consumer"] and not retry["leased_until"] and not retry["error"]
        assert trigger({"record_id": "recTest"})["deduplicated"]
        # 成功后重发飞书请求只返回原任务，避免生成没有业务内容的成功记录。
        with db.lock:
            db.conn.execute("UPDATE dispatch_tasks SET status='成功' WHERE task_id=?", (tid,))
            db.conn.commit()
        done = trigger({"record_id": "recTest"})
        assert done["task_id"] == tid and done["deduplicated"] and done["status"] == "成功"
        assert trigger({"record_id": "rectest"})["task_id"] != tid


def test_retry_abnormal_template(flow):
    run, rows, client, gateway, tasks = flow
    rows["recT"]["状态"] = "创建异常"
    assert run()["ok"]
    assert rows["recT"]["状态"] == "已创建"
    assert client.update_record.call_args_list[0].args[-1] == {"状态": "创建中", "异常说明": ""}
    assert run()["skipped"] and len(tasks) == 2


@pytest.mark.parametrize("locked", [0, None])
def test_lock_busy_is_skipped_but_lock_error_fails(monkeypatch, locked):
    from unittest.mock import MagicMock  # 模拟命名锁的返回值，不访问生产库。
    for key in ("FEISHU_LINK_APP_TOKEN", "MYSQL_COLLECTION_DATABASE", "FEISHU_APP_ID", "FEISHU_APP_SECRET",
                "MYSQL_HOST", "MYSQL_USER", "TASKHUB_TOKEN"):
        monkeypatch.setenv(key, "test-only")
    client = Mock()
    monkeypatch.setattr(split, "BitableClient", client)
    mysql = MagicMock()
    cur = Mock()
    cur.fetchone.return_value = {"acquired": locked}
    mysql.return_value.connection.return_value.__enter__.return_value = (Mock(), cur)
    monkeypatch.setattr(split, "MysqlClient", mysql)
    if locked is None:
        with pytest.raises(RuntimeError, match="裂变锁失败"):
            split.run({"record_id": "recTest"})
    else:
        result = split.run({"record_id": "recTest"})
        assert result["ok"] and result["skipped"]
    client.return_value.get_record.assert_not_called()


def test_trigger(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-only")
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    assert split.JOB_NAME in list_jobs()
    with TestClient(create_app(db_path=tmp_path / "hub.sqlite")) as client:
        result = client.post("/api/admin/dispatch-tasks", headers={"X-Auth-Token": "test-only"},
                             json={"job": split.JOB_NAME, "payload": {"记录id": "recTest"}})
        assert result.status_code == 200, result.text
        assert result.json()["payload"]["记录id"] == "recTest"
        assert result.json()["schedule_type"] == "immediate"

        # 模拟 Worker 发起第二次 HTTP 调用，用真实路由验证按渠道选店和准备任务回查。
        def request(method, path, **kwargs):
            response = client.request(method, path, headers={"X-Auth-Token": "test-only"},
                                      json=kwargs.get("body"), params=kwargs.get("params"))
            assert response.status_code == 200, response.text
            return response.json()

        gateway = Mock()
        gateway._call.side_effect = request
        db = client.app.state.db
        with db.lock:
            catalog.create_device(db.conn, device_id="box-a")
            catalog.heartbeat_rpa(db.conn, "box-a", meta={"feishu_link_split_ready": True})
            db.conn.commit()
            parent = store.take_dispatch_task(db.conn, device_id="box-a")
        lease = {"task_id": parent["task_id"], "run_id": parent["run_id"]}
        for index, channel in enumerate(("抖音", "拼多多", "天猫")):
            with db.lock:
                key = f"shop-{index}"
                catalog.create_shop(db.conn, name="测试店", channel=channel, shop_key=key)
                catalog.create_account(db.conn, key, account_name="运营", login_device_ids=["box-a"])
                db.conn.commit()
            ref = {"channel": channel, "shop": "测试店", "record_id": f"recShop{index}", "link_no": f"L{index}"}
            fields = {"店铺账号": [{"text": "运营"}]}
            tid = split._dispatch(gateway, ref, fields, False)
            assert split._dispatch(gateway, ref, fields, True) == tid
            task = request("GET", "/api/admin/dispatch-tasks/" + tid)
            assert task["shop_key"] == key
            assert task["account_name"] == "运营"
            # 模拟调度通道回执丢失，再次请求必须返回同一任务，且每条明细保留自己的上架组。
            ref["record_id"] += "B"
            ref["link_no"] += "B"
            child = split._dispatch(gateway, ref, fields, False, lease)
            assert split._dispatch(gateway, ref, fields, True, lease) == child
            assert split._dispatch(gateway, ref, fields, False, lease) == child
            with db.lock:
                members = db.conn.execute(
                    "SELECT task_id, workflow_id, upstream_task_id FROM workflow_members WHERE task_id IN (?,?,?)",
                    (parent["task_id"], tid, child),
                ).fetchall()
                # 裂变只负责投递，每个准备任务都是独立根节点，重发不能改变分组。
                assert {m[0] for m in members} == {tid, child}
                assert len(members) == len({m[1] for m in members}) == 2
                assert all(not m[2] for m in members)
        stale = client.post("/dispatch/link-split", headers={"X-Auth-Token": "test-only"},
                            json={**gateway._call.call_args.kwargs["body"], "run_id": "old"})
        assert stale.status_code == 409


@pytest.fixture
def flow(monkeypatch):
    db = sqlite3.connect(":memory:")
    db.row_factory = lambda cur, row: dict(zip([c[0] for c in cur.description], row))
    db.create_function("IF", 3, lambda c, a, b: a if c else b)
    db.create_function("NOW", 0, lambda: "now")
    db.execute("""CREATE TABLE collect_sync_records(target_type, target_key, business_key_hash,
               status, target_record_id, task_id, synced_at, UNIQUE(target_type,target_key,business_key_hash))""")
    cur = Mock()
    cur.execute.side_effect = lambda sql, args: setattr(cur, "result", db.execute(sql.replace("%s", "?"), args))
    cur.fetchone.side_effect = lambda: cur.result.fetchone()
    cur.rowcount = 1
    ledger = split._Receipts(db, cur, "key")
    client, gateway = Mock(), Mock()
    monkeypatch.setattr(split, "_gateway", lambda: gateway)
    src = {"销售店铺": [{"record_ids": ["recA", "recB", "recA"]}], "状态": "创建中",
           "模板编号": "TEST1", "销售渠道": ["recC"], "创建人员": [{"id": "owner"}],
           "销售产品": ["recP"], "规格模版": ["recS"], "渠道类目": ["recK"], "选择素材": ["recM"],
           "品牌": "测试", "属性模版名称": "属性", "链接长标题": "长", "产品短标题": "短"}
    rows = {"recT": src, "recC": {"渠道名称": "拼多多"},
            "recA": {"店铺名称": "甲", "渠道": ["recC"], "店长": [{"id": "owner"}]},
            "recB": {"店铺名称": "乙", "渠道": ["recC"], "上架测试_运营": [{"id": "owner"}]},
            "recM": {"素材主图（1:1）": [{"file_token": "pic", "name": "ignored"}]}}
    client.get_record.side_effect = lambda a, t, rid: {"record": {"fields": rows[rid]}}
    client.update_record.side_effect = lambda a, t, rid, fields: rows[rid].update(fields)
    details, tasks = [], []

    def insert(a, t, records):
        for i, row in enumerate(records):
            rid = f"recDetail{i}"
            rows[rid] = {**row["fields"], "链接编号": f"L{i}"}
            details.append({"record_id": rid, "fields": rows[rid]})
        return {"records": details[::-1]}

    def call(method, path, **kwargs):
        if method == "GET":
            assert kwargs["params"]["job"] == "feishu_prepare_product"
            return {"items": [{"task_id": t["task_id"], "payload": {"source": t["payload"]}} for t in tasks]}
        assert path == "/api/admin/dispatch-tasks"
        tasks.append({**kwargs["body"], "task_id": str(len(tasks) + 1)})
        return tasks[-1]

    client.batch_create_records.side_effect = insert
    client.list_records.return_value = details
    gateway._call.side_effect = call
    yield lambda: split._execute(client, "base", "recT", ledger), rows, client, gateway, tasks
    db.close()


@pytest.mark.parametrize("channel", ["拼多多", "抖音", "天猫"])
@pytest.mark.parametrize("lost", ["insert", "post"])
def test_resume(flow, channel, lost):
    run, rows, client, gateway, tasks = flow
    rows["recC"]["渠道名称"] = channel
    fn = client.batch_create_records if lost == "insert" else gateway._call
    original = fn.side_effect

    def timeout(*args, **kwargs):
        original(*args, **kwargs)
        raise TimeoutError

    fn.side_effect = timeout
    with pytest.raises(TimeoutError):
        run()
    assert rows["recT"]["状态"] == "创建中"
    fn.side_effect = original
    assert run()["total"] == 2
    assert run()["skipped"]
    assert client.batch_create_records.call_count == 1
    assert rows["recDetail0"]["素材主图"] == [{"file_token": "pic"}]
    assert len(tasks) == 2
    assert tasks[0]["account_name"] == ""
    assert tasks[1]["payload"]["record_id"] == "recDetail1"
    assert all(t["prepare_feishu"] and t["job"] == split._PUBLISH[channel] for t in tasks)


@pytest.mark.parametrize("field", ["渠道", "上架测试_运营"])
def test_validation_before_write(flow, field):
    run, rows, client, gateway, tasks = flow
    rows["recA"]["店长"] = []
    rows["recB"][field] = []
    with pytest.raises(ValueError):
        run()
    assert rows["recT"]["状态"] == "创建异常"
    client.batch_create_records.assert_not_called()
    assert not tasks


def test_shadowbot_detail_already_exists(flow):
    run, rows, client, gateway, tasks = flow
    client.list_records.return_value = [{"record_id": "recOld", "fields": {
        "模板编号": [{"record_ids": ["recT"]}], "销售店铺": ["recB"]}}]
    with pytest.raises(RuntimeError, match="其他流程"):
        run()
    client.batch_create_records.assert_not_called()
    assert not tasks


def test_created_writeback_lost_response(flow):
    run, rows, client, gateway, tasks = flow
    original = client.update_record.side_effect

    def lost(*args):
        original(*args)
        raise TimeoutError

    client.update_record.side_effect = lost
    assert run()["状态"] == "已创建"
    assert len(tasks) == 2 and client.update_record.call_count == 1


def test_missing_writeback_only_retries_status(flow, monkeypatch):
    run, rows, client, gateway, tasks = flow
    monkeypatch.setattr("time.sleep", lambda _: None)
    original = client.update_record.side_effect
    client.update_record.side_effect = lambda *args: None
    with pytest.raises(RuntimeError, match="未确认飞书原模板"):
        run()
    assert len(tasks) == 2 and rows["recT"]["状态"] == "创建中"
    client.update_record.side_effect = original
    assert run()["状态"] == "已创建"
    assert len(tasks) == 2
    client.batch_create_records.assert_called_once()


def test_dispatch_unknown(flow):
    run, rows, client, gateway, tasks = flow
    gateway._call.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        run()
    gateway._call.side_effect = None
    gateway._call.return_value = {"items": []}
    with pytest.raises(RuntimeError, match="回执未知"):
        run()
    assert [c.args[0] for c in gateway._call.call_args_list] == ["POST", "GET"]
    assert rows["recT"]["状态"] == "创建中"


def test_retry_after_account_correction(flow):
    run, rows, client, gateway, tasks = flow
    original = gateway._call.side_effect

    def refuse(*args, **kwargs):
        raise split.TaskHubError("账号不属于该店铺") from HTTPError("https://example.com", 400, "", {}, None)

    gateway._call.side_effect = refuse
    with pytest.raises(split.TaskHubError):
        run()
    rows["recDetail0"]["店铺账号"] = [{"text": "运营"}]
    gateway._call.side_effect = original
    assert run()["total"] == 2
    assert tasks[0]["account_name"] == "运营"
    client.batch_create_records.assert_called_once()


def _read_error(status, code):
    # 模拟 requests 在解析飞书业务码之前抛出的 HTTP 异常，原始 URL 不应进入重试日志。
    from requests import HTTPError as ReadError
    response = Mock(status_code=status)
    response.json.return_value = {"code": code, "msg": "secret"}
    return ReadError("https://example.com/secret", response=response)


@pytest.mark.parametrize("error", [_read_error(400, 1254043), _read_error(400, None),
                                   _read_error(429, 999), _read_error(503, None),
                                   TimeoutError(), split.FeishuApiError("busy", code=1254290)])
def test_retry_only_detail_read(flow, monkeypatch, error):
    run, rows, client, gateway, tasks = flow
    delays = []
    monkeypatch.setattr("time.sleep", delays.append)
    read = client.get_record.side_effect
    failures = [error] * 3

    def flaky(base, table, rid):
        if rid == "recDetail1" and failures:
            raise failures.pop()
        return read(base, table, rid)

    client.get_record.side_effect = flaky
    assert run()["ok"] and rows["recT"]["状态"] == "已创建"
    assert delays == [2, 5, 10]
    assert len(tasks) == 2 and client.batch_create_records.call_count == 1


def test_exhausted_read_resumes_without_duplicate(flow, monkeypatch):
    run, rows, client, gateway, tasks = flow
    read = client.get_record.side_effect
    delays = []
    monkeypatch.setattr("time.sleep", delays.append)

    def unavailable(base, table, rid):
        if rid == "recDetail1":
            raise _read_error(400, 1254043)
        return read(base, table, rid)

    client.get_record.side_effect = unavailable
    with pytest.raises(RuntimeError, match="recDetail1.*1254043") as err:
        run()
    assert "secret" not in str(err.value)
    assert delays == [2, 5, 10] and len(tasks) == 1 and rows["recT"]["状态"] == "创建中"
    client.get_record.side_effect = read
    assert run()["ok"] and len(tasks) == 2 and client.batch_create_records.call_count == 1


@pytest.mark.parametrize("status,code", [(400, 1254001), (403, 1254043), (401, None)])
def test_permanent_read_error_stops_immediately(status, code):
    client = Mock()
    client.get_record.side_effect = _read_error(status, code)
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        split._fields(client, "base", split._DETAIL, "recD")
    assert client.get_record.call_count == 1


@pytest.mark.parametrize("field,value,reason", [
    ("渠道", ["recOther"], "渠道不符"),
    ("上架测试_运营", [{"id": "other"}], "无权限"),
])
def test_filter_shops_before_insert(flow, field, value, reason):
    """跨渠道任职或同渠道无权限时，只给合格店铺建明细，重复触发不补发。"""
    run, rows, client, gateway, tasks = flow
    rows["recB"][field] = value
    result = run()
    assert result["total"] == 1
    assert result["skipped_shops"] == [{"shop": "乙", "reason": reason}]
    assert rows["recT"]["状态"] == "已创建"
    assert reason in rows["recT"]["异常说明"]
    assert rows["recDetail0"]["销售店铺"] == ["recA"]
    assert run()["skipped"]
    assert len(tasks) == client.batch_create_records.call_count == 1


def test_only_operator_matches(flow):
    run, rows, client, gateway, tasks = flow
    rows["recA"]["渠道"] = ["recOther"]
    rows["recA"]["店铺名称"] = "乙"
    assert run()["total"] == 1
    assert rows["recDetail0"]["销售店铺"] == ["recB"]


def test_ready_check_never_mixes_partial_product_config(tmp_path, monkeypatch):
    """旧表可用时也不能拼接新商品配置。裂变专用表优先，检查过程不污染常驻进程。"""
    import os  # 比较检查前后的环境，确认文件值没有被写入进程。
    from taskhub_sdk import split_env
    from domains.product.settings import _FIELDS

    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    for field in _FIELDS:
        monkeypatch.delenv("PRODUCT_FEISHU_" + field, raising=False)
    monkeypatch.delenv("FEISHU_LINK_APP_TOKEN", raising=False)
    for key in ("MYSQL_COLLECTION_DATABASE", "MYSQL_HOST", "MYSQL_USER", "FEISHU_APP_ID",
                "FEISHU_APP_SECRET", "TASKHUB_TOKEN", "DOUDIAN_FEISHU_APP_TOKEN"):
        monkeypatch.setenv(key, "test-only")
    assert split_env._split_ready()
    folder = tmp_path / "config/product"
    folder.mkdir(parents=True)
    (folder / ".env").write_text("PRODUCT_FEISHU_SPEC_TABLE=example", "utf8")
    assert split_env._split_ready()
    monkeypatch.setenv("PRODUCT_FEISHU_SPEC_TABLE", "partial")
    assert not split_env._split_ready()
    folder = tmp_path / "config/feishu"
    folder.mkdir()
    (folder / ".env").write_text("FEISHU_LINK_APP_TOKEN=test-only", "utf8")
    assert not split_env._split_ready()
    monkeypatch.setenv("FEISHU_LINK_APP_TOKEN", "own")
    before = dict(os.environ)
    assert split_env._split_ready()
    assert dict(os.environ) == before
