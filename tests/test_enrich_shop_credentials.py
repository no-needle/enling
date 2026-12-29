# -*- coding: utf-8 -*-
"""领取/创建任务时补齐 shop_info 空密码。"""

from __future__ import annotations

import sqlite3

from taskhub_server.app import catalog, db as hub_db
from taskhub_server.app.store import _enrich_payload_shop_credentials


def _mem_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    hub_db.init_schema(conn)
    return conn


def test_enrich_fills_empty_password_from_catalog():
    conn = _mem_conn()
    # 登录设备校验会查 devices 表；先登记本机。
    conn.execute(
        "INSERT INTO devices(device_id, display_name, enabled, created_at, updated_at) "
        "VALUES ('waai002', 'test', 1, datetime('now'), datetime('now'))"
    )
    catalog.create_shop(
        conn,
        shop_key="哇爱旗舰店",
        name="哇爱旗舰店",
        channel="天猫",
        platform="tianmao",
        enabled=True,
    )
    catalog.create_account(
        conn,
        "哇爱旗舰店",
        account_name="哇爱旗舰店:数据员",
        login_id="19179655345",
        password="Secret1!",
        login_device_ids=["waai002"],
        enabled=True,
    )
    body = {
        "account_name": "哇爱旗舰店:数据员",
        "shop_info": {
            "shop_key": "哇爱旗舰店",
            "name": "哇爱旗舰店",
            "channel": "天猫",
            "platform": "tianmao",
            "accounts": [
                {
                    "account_name": "哇爱旗舰店:数据员",
                    "login_id": "19179655345",
                    "phone": "19179655345",
                    "password": "",
                    "enabled": True,
                    "login_device_ids": ["waai002"],
                }
            ],
        },
    }
    changed = _enrich_payload_shop_credentials(
        conn, body, shop_key="哇爱旗舰店", account_name="哇爱旗舰店:数据员"
    )
    assert changed is True
    assert body["shop_info"]["accounts"][0]["password"] == "Secret1!"


def test_doudian_sms_source_per_account(monkeypatch):
    """同设备账号独立取码，排队期间切换或恢复默认均在领单时生效。"""
    from applications.doudian_publish.src.publish import _task_login_settings
    from doudian.browser.sms_code import resolve_sms_provider

    monkeypatch.setenv("DOUDIAN_SMS_PROVIDER", "fnyunhao")
    conn = _mem_conn()
    catalog.create_shop(conn, shop_key="demo", name="测试", channel="抖音", platform="doudian")
    old = catalog.create_account(conn, "demo", account_name="旧账号", phone="10001")
    # 模拟旧表升级，重复初始化也应保留已登记的手机号和默认来源。
    conn.execute("ALTER TABLE shop_accounts DROP COLUMN use_fnyunhao")
    hub_db.init_schema(conn)
    hub_db.init_schema(conn)
    new = catalog.create_account(conn, "demo", account_name="新账号", phone="10002", use_fnyunhao=False)
    body = {}

    def read(name):
        _enrich_payload_shop_credentials(conn, body, shop_key="demo", account_name="")
        return _task_login_settings({"account_name": name}, body["shop_info"])

    assert read("旧账号") == ("10001", None)
    assert resolve_sms_provider(read("旧账号")[1]) == "fnyunhao"
    assert read("新账号") == ("10002", "mysql")
    catalog.update_account(conn, new["id"], use_fnyunhao=True)
    catalog.update_account(conn, new["id"], note="保留配置")
    assert read("新账号") == ("10002", "fnyunhao")
    catalog.update_account(conn, old["id"], use_fnyunhao=False)
    assert read("旧账号") == ("10001", "mysql")
    catalog.update_account(conn, new["id"], reset_sms_provider=True)
    assert read("新账号") == ("10002", None)
