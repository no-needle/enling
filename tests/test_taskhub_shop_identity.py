"""验证店铺用渠道和原名匹配业务，用稳定编号关联账号与调度任务。"""

# sqlite3 提供一次性内存库；只初始化调度表，不读取开发库或生产账号。
import sqlite3

# pytest 负责管理连接生命周期，并检查冲突是否返回明确的业务错误。
import pytest

from taskhub_server.app import catalog, db, store


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_schema(connection)
    try:
        yield connection
    finally:
        connection.close()


def test_same_name_routes_to_own_channel_account(conn):
    # 账号也故意同名，确保取到的是对应渠道的账号记录，而不是列表里的第一条。
    expected = {}
    for channel in ("抖音", "天猫", "拼多多"):
        shop = catalog.create_shop(conn, name="旗舰店", channel=channel)
        account = catalog.create_account(conn, shop["shop_key"], account_name="主账号", phone=f"mock-{channel}")
        expected[channel] = (shop["shop_key"], account["id"])
    assert expected["抖音"][0] == "旗舰店"
    assert len({key for key, _ in expected.values()}) == 3
    shops = catalog.list_shops(conn)
    for channel, identity in expected.items():
        matched = store._match_channel_shop(shops, "旗舰店", channel)
        assert (matched["shop_key"], matched["accounts"][0]["id"]) == identity
        task = store.create_dispatch_task(conn, job="test", shop_key=matched["shop_key"], account_name="主账号")
        payload = task["payload"]
        assert (payload["销售渠道"], payload["销售店铺"]) == (channel, "旗舰店")
        assert payload["shop_info"]["accounts"][0]["phone"] == f"mock-{channel}"


def test_same_channel_rejects_duplicates_even_with_custom_key(conn):
    catalog.create_shop(conn, name="旗舰店", channel="抖音", shop_key="custom")
    with pytest.raises(ValueError, match="店铺.*已存在"):
        catalog.create_shop(conn, name=" 旗舰店 ", channel=" 抖音 ", shop_key="other")
    with pytest.raises(ValueError, match="shop_key"):
        catalog.create_shop(conn, name="旗舰店", channel="天猫", shop_key="custom")


def test_update_checks_merged_identity_and_keeps_account(conn):
    catalog.create_shop(conn, name="旗舰店", channel="抖音")
    catalog.create_shop(conn, name="专营店", channel="天猫", shop_key="stable")
    account = catalog.create_account(conn, "stable", account_name="主账号")
    changed = catalog.update_shop(conn, "stable", name=" 旗舰店 ")
    assert changed["name"] == "旗舰店" and changed["shop_key"] == "stable"
    assert changed["accounts"][0]["id"] == account["id"]
    with pytest.raises(ValueError, match="店铺.*已存在"):
        catalog.update_shop(conn, "stable", channel=" 抖音 ")
    assert catalog.update_shop(conn, "stable", note="备注")["channel"] == "天猫"


def test_auto_key_handles_truncation_and_reserved_suffix(conn):
    # 店名超过编号长度时，直接拼渠道再截断仍会撞号；带渠道的候选也可能已被手填占用。
    title = "长" * 64
    catalog.create_shop(conn, name=title, channel="抖音")
    catalog.create_shop(conn, name="其他店", channel="天猫", shop_key="长" * 61 + "_天猫")
    other = catalog.create_shop(conn, name=title, channel="天猫")
    assert other["name"] == title and len(other["shop_key"]) <= 64
    assert len({s["shop_key"] for s in catalog.list_shops(conn)}) == 3
