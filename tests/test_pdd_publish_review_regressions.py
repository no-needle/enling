"""验证拼多多回写状态、单项改价、队列保护和提交写入前的租约。"""

# SimpleNamespace 模拟飞书加载器和商品管理客户端。
from types import SimpleNamespace

import pytest  # 使用参数化覆盖平台每一种核验状态。

from apps.pdd_publish import _submit_flag
from apps import pdd_publish
from pdd import goods_admin, queue
from pdd.publish import commit, pipeline
from pdd.publish._lease import _LeaseLost, _guard_lease
from pdd.publish.feishu import write_publish_result
from taskhub_server.app.routers.admin import _merge_publish_payload


def test_channel_pdd_account_routes_to_worker_session(monkeypatch):
    monkeypatch.setattr(pdd_publish, "_resolve_account_alias", lambda value: f"pdd_{value}")
    monkeypatch.setattr(pdd_publish, "_session_alias_exists", lambda alias: alias.startswith("pdd_"))
    shop_info = {
        "name": "测试店", "shop_key": "pdd-test",
        "accounts": [{"account_name": "本店别名", "enabled": True, "login_device_ids": ["box-a"]}],
    }
    payload = _merge_publish_payload(
        {"default_payload": {"account": "其他店", "session_path": "other.json"}},
        shop="测试店", record_id="record", channel="拼多多", source={"task_id": "source"},
        shop_info=shop_info, account_name="本店别名", legacy_source_id="source",
    )
    assert payload["shop_info"] == shop_info
    assert payload["account"] == payload["account_name"] == "本店别名"
    assert "session_path" not in payload
    assert pdd_publish._task_session_account({**payload, "_worker_device_id": "box-a"}, shop_info) == "pdd_本店别名"
    with pytest.raises(pdd_publish.PublishError, match="未绑定本机"):
        pdd_publish._task_session_account({**payload, "_worker_device_id": "box-b"}, shop_info)
    with pytest.raises(pdd_publish.PublishError, match="未收到本机可用"):
        pdd_publish._task_session_account({"source_task_id": "source"}, {})


def test_normalize_alias_strips_taskhub_role():
    """TaskHub「店铺:角色」必须归一成店铺干名，不能变成 pdd_店铺_角色。"""
    from pdd.session.store import normalize_alias

    assert normalize_alias("哇爱旗舰店:数据员") == "pdd_哇爱旗舰店"
    assert normalize_alias("哇爱旗舰店：运营") == "pdd_哇爱旗舰店"
    assert normalize_alias("pdd_哇爱-旗舰店:数据员") == "pdd_哇爱旗舰店"


def test_taskhub_subaccount_falls_back_to_shop_session(monkeypatch):
    """TaskHub「店铺:角色」应对到店铺级 Session，而不是 pdd_店铺_角色.json。"""
    from pdd.publish import auto_run

    class Meta:
        def __init__(self, alias, shop_name, display_alias=None):
            self.alias = alias
            self.shop_name = shop_name
            self.display_alias = display_alias or alias

    class Store:
        def exists(self, alias):
            from pdd.session.store import normalize_alias

            return normalize_alias(alias) == "pdd_哇爱旗舰店"

        def list_accounts(self):
            return [Meta("pdd_哇爱旗舰店", "哇爱旗舰店")]

    monkeypatch.setattr("pdd.session.store.AccountStore", Store)
    monkeypatch.setattr(auto_run, "AccountStore", Store, raising=False)
    # _resolve_account_alias 内部 from ..session.store import AccountStore
    import pdd.session.store as session_store

    monkeypatch.setattr(session_store, "AccountStore", Store)
    assert auto_run._resolve_account_alias("哇爱旗舰店:数据员") == "pdd_哇爱旗舰店"
    assert auto_run._resolve_account_alias("哇爱旗舰店_拼多多") == "pdd_哇爱旗舰店"

    shop_info = {
        "name": "哇爱旗舰店_拼多多",
        "shop_key": "哇爱旗舰店",
        "accounts": [{
            "account_name": "哇爱旗舰店:数据员",
            "login_id": "19179655345",
            "phone": "19179655345",
            "password": "secret",
            "enabled": True,
            "login_device_ids": ["waai017"],
        }],
    }
    monkeypatch.setattr(pdd_publish, "_session_alias_exists", lambda alias: alias == "pdd_哇爱旗舰店")
    # 使用真实解析（不要整函数 mock），验证子账号 → 店铺 Session。
    alias = pdd_publish._task_session_account(
        {
            "account": "哇爱旗舰店:数据员",
            "account_name": "哇爱旗舰店:数据员",
            "_worker_device_id": "waai017",
            "source_task_id": "source",
        },
        shop_info,
    )
    assert alias == "pdd_哇爱旗舰店"
    login_id, password, phone = pdd_publish._login_credentials_from_shop(
        {"account_name": "哇爱旗舰店:数据员", "_worker_device_id": "waai017"},
        shop_info,
    )
    # 登录账号用**账号名**，不是手机号（2026-12-09 杰哥定）。
    #
    # 拼多多子账号要用「店铺名:子账号名」登录，填绑定手机号只在主账号场景成立。
    # 原断言是 ``login_id == phone == "19179655345"``，那是按主账号口径写的。
    # ``phone`` 仍然是手机号——它只服务短信二次验证，与登录账号无关。
    assert login_id == "哇爱旗舰店:数据员"
    assert phone == "19179655345"
    assert password == "secret"


def test_missing_session_still_resolves_shop_alias(monkeypatch):
    """本机还没有 Session 文件时，别名仍应是店铺干名，方便 auto_login 落盘。"""
    from pdd.publish import auto_run

    class Store:
        def exists(self, alias):
            return False

        def list_accounts(self):
            return []

    import pdd.session.store as session_store

    monkeypatch.setattr(session_store, "AccountStore", Store)
    assert auto_run._resolve_account_alias("哇爱旗舰店:数据员") == "pdd_哇爱旗舰店"
    monkeypatch.setattr(pdd_publish, "_session_alias_exists", lambda _alias: False)
    alias = pdd_publish._task_session_account(
        {
            "account": "哇爱旗舰店:数据员",
            "account_name": "哇爱旗舰店:数据员",
            "_worker_device_id": "waai017",
            "source_task_id": "source",
            "shop": "哇爱旗舰店_拼多多",
        },
        {
            "shop_key": "哇爱旗舰店",
            "name": "哇爱旗舰店_拼多多",
            "accounts": [{
                "account_name": "哇爱旗舰店:数据员",
                "enabled": True,
                "login_device_ids": ["waai017"],
            }],
        },
    )
    assert alias == "pdd_哇爱旗舰店"


@pytest.mark.parametrize(("state", "valid", "expected"), [
    ("online", True, "已上架"),
    ("online", False, "数据异常"),
    ("offline", False, "数据异常"),
    ("pending", True, "数据异常"),
    ("unknown", False, "数据异常"),
])
def test_feishu_status_comes_from_verification(state, valid, expected):
    writes = []
    loader = SimpleNamespace(update_publish_status=lambda *args, **kwargs: writes.append(kwargs))
    result = write_publish_result("record", {
        "ok": True, "submitted": True, "goods_id": 123, "verify": {"state": state, "ok": valid},
    }, loader=loader)
    assert result["status"] == writes[0]["status"] == expected
    assert writes[0]["status"] in {"已上架", "数据异常"}
    assert bool(writes[0]["publish_time_ms"]) == (expected == "已上架")
    if state == "pending":
        assert "审核中" in writes[0]["remark"]


def test_skipped_task_never_writes_feishu():
    loader = SimpleNamespace(update_publish_status=lambda *_a, **_k: pytest.fail("不应写入"))
    assert write_publish_result("record", {"ok": True, "skipped": True}, loader=loader)["skipped"]


@pytest.mark.parametrize(("args", "expected"), [
    ({"price": 3100}, {"single_price": 3100}),
    ({"group_price": 3000}, {"group_price": 3000}),
    ({"price": 3100, "group_price": 3000}, {"single_price": 3100, "group_price": 3000}),
])
def test_price_patch_only_includes_supplied_fields(monkeypatch, args, expected):
    requests = []
    monkeypatch.setattr(commit, "update_commit_info", lambda client, **data: requests.append(data) or {"success": True})
    goods_admin.update_price(None, 1, 2, cat_id=3, **args)
    assert requests[0]["extra"]["groups"] == expected
    sku = requests[0]["extra"]["skus"][0]
    assert ("price" in sku) == ("price" in args)
    assert ("multi_price" in sku) == ("group_price" in args)


def test_submit_requires_boolean_and_lost_owner_cannot_write():
    assert _submit_flag("false") is False
    with pytest.raises(pipeline.PublishError):
        _submit_flag("no")

    def lost():
        raise RuntimeError("已失主")

    with _guard_lease(lost), pytest.raises(_LeaseLost):
        pipeline._leased_write(lambda: pytest.fail("失主后不应发出请求"))


def test_account_list_validates_before_any_worker_starts():
    with pytest.raises(queue.PddQueueError, match="alias"):
        queue.run_multi_account_loop(
            [{"alias": "first", "shop": "测试店"}, {"shop": "测试店"}],
            publish_fn_factory=lambda _: pytest.fail("不应启动首个账号"),
        )


def test_missing_session_stops_before_any_account_starts(monkeypatch):
    class Store:
        def exists(self, alias):
            return alias == "first"

    monkeypatch.setattr("pdd.session.store.AccountStore", lambda: Store())
    with pytest.raises(queue.PddQueueError, match="Session"):
        queue.run_multi_account_loop(
            [{"alias": "first", "shop": "测试店"}, {"alias": "second", "shop": "测试店"}],
        )


def test_renew_keeps_open_lease_on_network_error_and_stops_on_reject():
    from common.taskhub import TaskHubError
    from common.taskhub.lease import decide_renew

    until = "2099-01-01T00:00:00.000000Z"
    assert decide_renew(None, TaskHubError("连不上网关"), until=until) == "keep"
    assert decide_renew({"renewed": False}, None, until=until) == "lost"
    assert decide_renew(
        {"renewed": True, "leased_until": "2099-01-01T00:10:00.000000Z"},
        None,
        until=until,
    ) == "extend"


def test_existing_goods_id_is_verified_without_submit():
    calls = []

    class Verified:
        def to_dict(self):
            return {"state": "pending", "ok": True}

    report = pipeline._reconcile_recorded_goods(
        {"商品ID": "88"},
        client=None,
        verify_fn=lambda goods_id, **kwargs: calls.append(goods_id) or Verified(),
    )
    assert calls == [88]
    assert report["reconciled"] is True
    assert report["submitted"] is False
    assert report["ok"] is False
    assert pipeline._reconcile_recorded_goods({"_force_republish": True, "商品ID": "88"}, None, None) is None


def test_lost_submit_response_is_recorded_without_resending(monkeypatch):
    # Timeout 模拟平台可能受理、但客户端没有收到回执的情况。
    from requests import Timeout

    attempts = []

    class Committer:
        def __init__(self, client):
            self.client = client

        def submit(self, body):
            attempts.append((self.client.retry_backoff_ms, body))
            raise Timeout("回执丢失")

    monkeypatch.setattr(pipeline, "GoodsCommit", Committer)
    original = SimpleNamespace(retry_backoff_ms=(2000, 5000))
    report = {"goods_id": 1, "steps": []}
    pipeline._submit_once(report, Committer(original), {"goods_id": 1})
    assert attempts == [((), {"goods_id": 1})]
    assert report["submission_uncertain"] is True
    assert report["submitted"] is False
    assert original.retry_backoff_ms == (2000, 5000)
