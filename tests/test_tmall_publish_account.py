"""验证设备选账号及天猫任务调用浏览器的参数。"""

from contextlib import nullcontext  # 用轻量上下文模拟 Chrome 标签的生命周期。

import pytest  # 参数化覆盖设备绑定和账号歧义。

from apps import tmall_publish
from apps.registry import get_job
from tmall import browser
from tmall.browser import runtime


@pytest.fixture
def shop():
    return {"name": "示例天猫店", "accounts": [
        {"account_name": "13900000001", "enabled": True, "login_device_ids": ["box-a"]},
        {"account_name": "13900000002", "enabled": True, "login_device_ids": ["box-b"]},
    ]}


def test_requested_account_must_match_device(shop):
    with pytest.raises(tmall_publish.AutoPublishError, match="未绑定本机"):
        tmall_publish._task_login_phone(
            {"account_name": "13900000001", "_worker_device_id": "box-b"}, shop
        )


def test_unique_device_account_selected(shop):
    assert (
        tmall_publish._task_login_phone({"_worker_device_id": "box-b"}, shop)
        == "13900000002"
    )


def test_ambiguous_accounts_on_shared_device(shop):
    shop["accounts"][0]["login_device_ids"] = ["box-a", "box-c"]
    shop["accounts"][1]["login_device_ids"] = ["box-b", "box-c"]
    with pytest.raises(tmall_publish.AutoPublishError, match="唯一"):
        tmall_publish._task_login_phone({"_worker_device_id": "box-c"}, shop)


def test_skip_login_when_disabled(monkeypatch, shop):
    """ensure_login=false 仍开页做 Session / 类目页（规格）。"""
    page = object()
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    monkeypatch.setattr(runtime, "launch_tmall_page", lambda **_: nullcontext(page))

    def boom(*_a, **_k):
        raise AssertionError("不应调用 ensure_login")

    monkeypatch.setattr(browser, "ensure_login", boom)
    import tmall.publish as pub

    monkeypatch.setattr(
        pub,
        "export_session_from_page",
        lambda p: {"ok": True, "path": "tmall/.tmall_session.json"},
    )
    monkeypatch.setattr(
        pub,
        "open_category_page",
        lambda p: {
            "ok": True,
            "url": "https://sell.publish.tmall.com/tmall/ai/category.htm",
        },
    )
    out = tmall_publish.run({"shop_info": shop, "ensure_login": False})
    assert out["ok"] is True
    assert out["login"] == {"skipped": True}
    assert out["session"]["ok"] is True
    assert out["category_page"]["ok"] is True
    assert out["shop"] == "示例天猫店"


def test_all_steps_disabled_no_browser(monkeypatch, shop):
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)

    def boom(**_):
        raise AssertionError("不应启动浏览器")

    monkeypatch.setattr(runtime, "launch_tmall_page", boom)
    assert tmall_publish.run(
        {
            "shop_info": shop,
            "ensure_login": False,
            "export_session": False,
            "open_category_page": False,
        }
    ) == {
        "ok": True,
        "shop": "示例天猫店",
        "login": {"skipped": True},
        "session": {"skipped": True},
        "category_page": {"skipped": True},
    }


def test_shop_info_non_dict_does_not_crash(monkeypatch):
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    with pytest.raises(tmall_publish.AutoPublishError, match="缺少登录"):
        tmall_publish.run({"shop_info": "bad", "ensure_login": True})


def test_registered_job_logs_in_with_sms_fallback(monkeypatch, shop):
    page = object()
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    monkeypatch.setattr(runtime, "launch_tmall_page", lambda **_: nullcontext(page))

    def login(current, *, phone=None, account_name=None, password=None):
        assert current is page
        assert account_name == "13900000002"
        assert phone == "13900000002"
        assert not password
        return {"ok": True, "method": "sms"}

    monkeypatch.setattr(browser, "ensure_login", login)
    import tmall.publish as pub

    monkeypatch.setattr(
        pub,
        "export_session_from_page",
        lambda p: {"ok": True, "path": "sess.json"},
    )
    monkeypatch.setattr(
        pub,
        "open_category_page",
        lambda p: {"ok": True, "url": "https://sell.publish.tmall.com/x"},
    )
    assert get_job("tmall_publish")(
        {"shop_info": shop, "_worker_device_id": "box-b"}
    ) == {
        "ok": True,
        "login": {"ok": True, "method": "sms"},
        "shop": "示例天猫店",
        "session": {"ok": True, "path": "sess.json"},
        "category_page": {
            "ok": True,
            "url": "https://sell.publish.tmall.com/x",
        },
    }


def test_publish_uses_password_when_present(monkeypatch, shop):
    shop["accounts"][1]["password"] = "secret-pw"
    shop["accounts"][1]["phone"] = "19100000002"
    page = object()
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    monkeypatch.setattr(runtime, "launch_tmall_page", lambda **_: nullcontext(page))

    def login(current, *, phone=None, account_name=None, password=None):
        assert account_name == "13900000002"
        assert password == "secret-pw"
        assert phone == "19100000002"
        return {"ok": True, "method": "password"}

    monkeypatch.setattr(browser, "ensure_login", login)
    import tmall.publish as pub

    monkeypatch.setattr(
        pub, "export_session_from_page", lambda p: {"ok": True, "path": "s.json"}
    )
    monkeypatch.setattr(
        pub, "open_category_page", lambda p: {"ok": True, "url": "https://x"}
    )
    out = tmall_publish.run({"shop_info": shop, "_worker_device_id": "box-b"})
    assert out["login"]["method"] == "password"


def test_publish_error_becomes_auto_publish_error(monkeypatch, shop):
    page = object()
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    monkeypatch.setattr(runtime, "launch_tmall_page", lambda **_: nullcontext(page))
    monkeypatch.setattr(browser, "ensure_login", lambda *_a, **_k: {"ok": True})
    import tmall.publish as pub
    from tmall.publish import PublishError

    monkeypatch.setattr(
        pub,
        "export_session_from_page",
        lambda _p: (_ for _ in ()).throw(PublishError("缺 Cookie")),
    )
    with pytest.raises(tmall_publish.AutoPublishError, match="缺 Cookie"):
        tmall_publish.run({"shop_info": shop, "_worker_device_id": "box-b"})
