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
        tmall_publish._task_login_phone({"account_name": "13900000001", "_worker_device_id": "box-b"}, shop)


def test_unique_device_account_selected(shop):
    assert tmall_publish._task_login_phone({"_worker_device_id": "box-b"}, shop) == "13900000002"


def test_ambiguous_accounts_on_shared_device(shop):
    shop["accounts"][0]["login_device_ids"] = ["box-a", "box-c"]
    shop["accounts"][1]["login_device_ids"] = ["box-b", "box-c"]
    with pytest.raises(tmall_publish.AutoPublishError, match="唯一"):
        tmall_publish._task_login_phone({"_worker_device_id": "box-c"}, shop)


def test_skip_login_when_disabled(monkeypatch, shop):
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    assert tmall_publish.run({"shop_info": shop, "ensure_login": False}) == {
        "ok": True, "login": {"skipped": True}, "shop": "示例天猫店",
    }


def test_shop_info_non_dict_does_not_crash(monkeypatch):
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    with pytest.raises(tmall_publish.AutoPublishError, match="缺少登录手机号"):
        tmall_publish.run({"shop_info": "bad", "ensure_login": True})


def test_registered_job_logs_in(monkeypatch, shop):
    page = object()
    monkeypatch.setattr(tmall_publish, "load_envs", lambda name: None)
    monkeypatch.setattr(runtime, "launch_tmall_page", lambda **_: nullcontext(page))

    def login(current, *, phone):
        assert current is page
        assert phone == "13900000002"
        return {"ok": True}

    monkeypatch.setattr(browser, "ensure_login", login)
    assert get_job("tmall_publish")({"shop_info": shop, "_worker_device_id": "box-b"}) == {
        "ok": True, "login": {"ok": True}, "shop": "示例天猫店",
    }
