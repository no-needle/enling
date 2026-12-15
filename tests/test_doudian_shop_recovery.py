"""模拟抖店登录跳转和切店，不发送短信，不调用正式发布。"""

# Mock 记录退登、导航次数，避免测试依赖真实浏览器和账号。
from unittest.mock import Mock

# pytest 提供隔离的替换和失败断言。
import pytest

from doudian.publish import auto


@pytest.fixture
def flow(monkeypatch):
    class BrowserMock(Mock):
        @property
        def page(self):
            return self._page

    browser = BrowserMock()
    browser._page = Mock()
    browser.page.is_closed.return_value = False
    browser.page.shop = "其他店"
    monkeypatch.setattr(auto, "read_current_shop_name", lambda page: page.shop)
    monkeypatch.setattr(auto, "rpa_action", lambda fn, *a, **kw: fn(*a, **kw))
    monkeypatch.setattr(auto, "doudian_ensure_login", Mock(return_value={}))
    monkeypatch.setattr(auto, "doudian_switch_shop", Mock(side_effect=auto.BrowserLoginError("找不到店铺")))
    monkeypatch.setattr(auto, "doudian_logout", Mock())
    return browser


def test_relogin_once(flow):
    def login(browser, **kwargs):
        if auto.doudian_logout.called:
            browser.page.shop = "目标店 旗舰店 正常营业"
        return {}

    auto.doudian_ensure_login.side_effect = login
    auto._verify_publish_shop(flow, "目标店", login=True, login_phone="13000000000")
    auto.doudian_logout.assert_called_once_with(flow.page)
    assert auto.doudian_ensure_login.call_count == 2


@pytest.mark.parametrize("phone,sent,count", [(None, False, 0), ("13000000000", True, 0), ("13000000000", False, 1)])
def test_no_retry_loop(flow, phone, sent, count):
    auto.doudian_ensure_login.return_value = {"phone_login": {"attempted": sent}}
    with pytest.raises(auto.AutoPublishError):
        auto._verify_publish_shop(flow, "目标店", login=True, login_phone=phone)
    assert auto.doudian_logout.call_count == count


def test_recover_closed_tab(flow):
    flow.page.is_closed.return_value = True
    auto.doudian_ensure_login.side_effect = RuntimeError("页面关闭")
    flow._select_cdp_page.return_value.is_closed.return_value = False
    flow._select_cdp_page.return_value.shop = "目标店"
    auto._verify_publish_shop(flow, "目标店", login=True)
    auto.doudian_ensure_login.assert_called_once()
    flow._select_cdp_page.assert_called_once()


def test_reject_similar_shop_without_logout(flow):
    flow.page.shop = "目标店二店"
    with pytest.raises(auto.AutoPublishError):
        auto._verify_publish_shop(flow, "目标店", login=False)
    auto.doudian_logout.assert_not_called()
    auto.doudian_switch_shop.assert_not_called()


def test_closed_tab_can_continue_login_and_switch(flow):
    flow.page.is_closed.return_value = True
    new = flow._select_cdp_page.return_value
    new.is_closed.return_value = False
    new.shop = "其他店"
    auto.doudian_ensure_login.side_effect = [RuntimeError("页面关闭"), {}]
    auto.doudian_switch_shop.side_effect = lambda page, target: setattr(page, "shop", target)
    auto._verify_publish_shop(flow, "目标店", login=True, login_phone="13000000000")
    auto.doudian_switch_shop.assert_called_once_with(new, "目标店")
    auto.doudian_logout.assert_not_called()
