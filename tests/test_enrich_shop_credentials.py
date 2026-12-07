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
