"""验证抖店任务复用已有 Chrome 标签，关闭连接时保留浏览器。"""

# SimpleNamespace 用来模拟页面和 CDP 连接，测试不会启动真实浏览器。
from types import SimpleNamespace

from doudian.browser import runtime


def test_connected_chrome_is_selected_before_profile_sync(monkeypatch):
    browser = runtime.DoudianPublishBrowser(user_data_dir="example-profile")
    events = []

    def attach(url):
        events.append(url)
        return browser

    monkeypatch.setattr(runtime, "probe_cdp", lambda url: True)
    monkeypatch.setattr(runtime, "sync_daily_default_profile", lambda path: events.append("sync"))
    monkeypatch.setattr(browser, "_open_via_cdp", attach)
    assert browser.open() is browser
    assert events == [browser.cdp_url]


def test_new_device_without_daily_profile_starts_automation_chrome(monkeypatch, tmp_path):
    profile = tmp_path / "automation"
    browser = runtime.DoudianPublishBrowser(user_data_dir=profile, sync_from_daily=True)
    events = []
    monkeypatch.setattr(runtime, "probe_cdp", lambda url: False)
    monkeypatch.setattr(runtime, "default_chrome_user_data_dir", lambda: tmp_path / "daily")
    monkeypatch.setattr(runtime, "sync_daily_default_profile", lambda path: events.append("sync"))
    monkeypatch.setattr(runtime, "ensure_chrome_cdp", lambda url, **kwargs: events.append(kwargs["user_data_dir"]))
    monkeypatch.setattr(browser, "_open_via_cdp", lambda url: browser)

    assert browser.open() is browser
    assert events == [profile]


def test_choose_doudian_tab_and_keep_context_open():
    browser = runtime.DoudianPublishBrowser(user_data_dir="example-profile")
    other = SimpleNamespace(url="https://myseller.taobao.com/", is_closed=lambda: False)
    shop = SimpleNamespace(url="https://fxg.jinritemai.com/publish", is_closed=lambda: False)
    events = []
    browser._context = SimpleNamespace(
        pages=[other, shop], new_page=lambda: events.append("new"), close=lambda: events.append("close"),
    )
    assert browser._select_cdp_page() is shop
    browser._attached_via_cdp = True
    browser._pw = SimpleNamespace(stop=lambda: events.append("disconnect"))
    browser.close()
    assert events == ["disconnect"]
