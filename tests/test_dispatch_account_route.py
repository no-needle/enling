"""模拟接口创建、飞书准备回报和下游领取，验证账号设备限制。"""

# sqlite3 提供隔离的内存库，测试不接触生产任务。
import sqlite3

# pytest 用参数组合覆盖三平台及不同的设备绑定数量。
import pytest

from taskhub_server.app import catalog, db, store


def _setup(devices, platform="doudian"):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    for device in ("box-a", "box-b", "box-c"):
        conn.execute("INSERT INTO devices(device_id, display_name, enabled, created_at, updated_at) "
                     "VALUES (?, 'test', 1, 'now', 'now')", (device,))
    channel = {"doudian": "抖音", "tmall": "天猫", "pdd": "拼多多"}[platform]
    catalog.create_shop(conn, shop_key="shop", name="测试店", channel=channel, platform=platform)
    catalog.create_account(conn, "shop", account_name="测试账号", login_device_ids=devices)
    return conn


@pytest.mark.parametrize("devices", [[], ["box-a"], ["box-a", "box-b"]])
def test_account_route_survives_prepare_ack(devices):
    conn = _setup(devices)
    store.create_app(conn, job_name="doudian_publish")
    parent = store.create_feishu_preparation(
        conn, job="doudian_publish", payload={"record_id": "recTest"},
        shop_key="shop", account_name="测试账号", assign_device=False, device_ids=[],
    )
    conn.commit()
    assert parent["device_ids"] == devices
    if devices:
        assert store.take_dispatch_task(conn, device_id="box-c") is None
    claim = store.take_dispatch_task(conn, device_id="box-a")
    result = store.ack_dispatch_task(
        conn, parent["task_id"], ok=True, run_id=claim["run_id"],
        leased_until=claim["leased_until"], result={"task_param": {"记录id": "recTest"}},
    )
    child = store.get_dispatch_by_id(conn, result["payload"]["downstream_task_id"])
    assert child["device_ids"] == child["payload"]["run_device_id"] == devices
    assert child["assign_device"] == bool(devices)
    if devices:
        assert store.take_dispatch_task(conn, device_id="box-c") is None
    assert store.take_dispatch_task(conn, device_id=devices[-1] if devices else "box-c")


@pytest.mark.parametrize("platform", ["doudian", "tmall", "pdd"])
@pytest.mark.parametrize("multiple", [False, True])
def test_prepare_resolves_account(platform, multiple):
    conn = _setup(["box-a"], platform)
    payload = {"record_id": "recTest"}
    if multiple:
        catalog.create_account(conn, "shop", account_name="另一账号", login_device_ids=["box-b"])
        payload["子账号"] = "另一账号"
    parent = store.create_feishu_preparation(
        conn, job=platform + "_publish", platform=platform, payload=payload, shop_key="shop",
    )
    assert parent["device_ids"] == (["box-b"] if multiple else ["box-a"])
    assert parent["payload"]["_downstream_config"]["task"]["account_name"] == parent["account_name"]


def test_explicit_route_is_not_widened():
    conn = _setup(["box-a", "box-b"])
    params = dict(job="doudian_publish", shop_key="shop", account_name="测试账号", assign_device=True)
    assert store.create_dispatch_task(conn, device_id="box-b", **params)["device_ids"] == ["box-b"]
    with pytest.raises(ValueError, match="登录设备"):
        store.create_dispatch_task(conn, device_id="box-c", **params)


def _bind(conn, devices):
    """在两个调度步骤之间模拟管理员修改账号，提交后下一次领取应立即生效。"""
    account = conn.execute("SELECT id FROM shop_accounts WHERE account_name=?", ("测试账号",)).fetchone()
    catalog.update_account(conn, account["id"], login_device_ids=devices)
    conn.commit()


def test_rebind_before_prepare_and_after_publish_queued():
    conn = _setup(["box-a"])
    app = store.create_app(conn, job_name="doudian_publish")
    payload = {"record_id": "recExample"}
    parent = store.create_feishu_preparation(
        conn, job="doudian_publish", payload=payload, shop_key="shop", assign_device=False,
    )
    assert parent["device_ids"] == ["box-a"]
    _bind(conn, ["box-b", "box-c"])
    assert store.list_dispatch_tasks(conn, device_id="box-a")[1] == 0
    items, count = store.list_dispatch_tasks(conn, device_id=["box-b", "box-c"])
    assert count == 1 and items[0]["device_ids"] == ["box-b", "box-c"]
    assert store.take_dispatch_task(conn, device_id="box-a") is None
    claim = store.take_dispatch_task(conn, device_id="box-b")
    assert claim["payload"]["shop_info"]["accounts"][0]["login_device_ids"] == ["box-b", "box-c"]
    done = store.ack_dispatch_task(
        conn, parent["task_id"], ok=True, run_id=claim["run_id"],
        leased_until=claim["leased_until"], result={"task_param": {"记录id": "recExample"}},
    )
    child_id = done["payload"]["downstream_task_id"]
    _bind(conn, ["box-a"])
    assert store.get_dispatch_by_id(conn, child_id)["device_ids"] == ["box-a"]
    assert store.take_dispatch_task(conn, device_id="box-b") is None
    child = store.take_dispatch_task(conn, device_id="box-a")
    assert child["task_id"] == child_id
    assert child["payload"]["run_device_id"] == ["box-a"]
    assert child["payload"]["shop_info"]["accounts"][0]["login_device_ids"] == ["box-a"]


def test_unbinding_only_releases_automatic_routes():
    conn = _setup(["box-a"])
    params = dict(job="doudian_publish", shop_key="shop", account_name="测试账号")
    manual = store.create_dispatch_task(conn, assign_device=True, device_id="box-a", **params)
    auto = store.create_dispatch_task(conn, assign_device=False, **params)
    _bind(conn, [])
    assert store.get_dispatch_by_id(conn, manual["task_id"])["device_ids"] == ["box-a"]
    assert store.get_dispatch_by_id(conn, auto["task_id"])["device_ids"] == []
    claim = store.take_dispatch_task(conn, device_id="box-c")
    assert claim["task_id"] == auto["task_id"]
    assert claim["payload"]["shop_info"]["accounts"][0]["login_device_ids"] == []


def test_bianjie_goods_uses_unique_account_device_when_not_explicitly_selected():
    """只选边界账号组时也绑定唯一启用账号，并用其登录设备约束领取。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    for device in ("waai052", "box-b"):
        conn.execute(
            "INSERT INTO devices(device_id, display_name, enabled, created_at, updated_at) "
            "VALUES (?, 'test', 1, 'now', 'now')",
            (device,),
        )
    catalog.create_shop(conn, shop_key="bianjie-bi", name="边界BI业务数据采集", channel="边界BI", platform="BI")
    catalog.create_account(
        conn, "bianjie-bi", account_name="边界采集账号", password="secret", login_device_ids=["waai052"],
    )
    catalog.create_account(
        conn, "bianjie-bi", account_name="已停用账号", login_device_ids=["box-b"], enabled=False,
    )
    task = store.create_dispatch_task(
        conn, job="bianjie_goods_overview", shop_key="bianjie-bi", assign_device=False,
        payload={"business_date": "2026-12-27"},
    )
    conn.commit()
    assert task["account_name"] == "边界采集账号"
    assert task["device_ids"] == ["waai052"]
    assert store.take_dispatch_task(conn, device_id="box-b") is None
    claim = store.take_dispatch_task(conn, device_id="waai052")
    assert claim["task_id"] == task["task_id"]
    assert claim["payload"]["account_name"] == "边界采集账号"
    assert claim["payload"]["shop_info"]["accounts"][0]["password"] == "secret"
    assert claim["payload"]["shop_info"]["accounts"][0]["login_device_ids"] == ["waai052"]


def test_legacy_unbound_bianjie_task_is_routed_on_next_claim():
    """升级前 account_name 为空的排队任务，首次领取前也补绑并限制到登录设备。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    for device in ("waai052", "box-b"):
        conn.execute(
            "INSERT INTO devices(device_id, display_name, enabled, created_at, updated_at) "
            "VALUES (?, 'test', 1, 'now', 'now')",
            (device,),
        )
    catalog.create_shop(conn, shop_key="bianjie-bi", name="边界BI业务数据采集", channel="边界BI", platform="BI")
    catalog.create_account(
        conn, "bianjie-bi", account_name="边界采集账号", password="secret", login_device_ids=["waai052"],
    )
    task = store.create_dispatch_task(
        conn, job="bianjie_goods_overview", shop_key="bianjie-bi", assign_device=False,
        payload={"business_date": "2026-12-27"},
    )
    # 模拟旧版本：任务行和 payload 都没有自动选中唯一账号。
    conn.execute(
        "UPDATE dispatch_tasks SET account_name = '', payload_json = ? WHERE task_id = ?",
        ('{"business_date": "2026-12-27"}', task["task_id"]),
    )
    conn.commit()
    assert store.take_dispatch_task(conn, device_id="box-b") is None
    assert store.get_dispatch_by_id(conn, task["task_id"])["account_name"] == "边界采集账号"
    claim = store.take_dispatch_task(conn, device_id="waai052")
    assert claim["task_id"] == task["task_id"]
    assert claim["payload"]["account_name"] == "边界采集账号"
    assert claim["payload"]["shop_info"]["accounts"][0]["login_device_ids"] == ["waai052"]
