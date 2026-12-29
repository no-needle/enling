"""验证抖店任务复用已有 Chrome 标签，关闭连接时保留浏览器。"""

# SimpleNamespace 用来模拟页面和 CDP 连接，测试不会启动真实浏览器。
from types import SimpleNamespace

# pytest 用于断言真实占用时只报错，不同步或启动第二个 Chrome。
import pytest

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


def test_stale_marker_does_not_block_isolated_launch(monkeypatch, tmp_path):
    # 模拟异常退出后文件仍存在，但没有进程占用，启动过程中不能删除锁文件。
    from taskhub_browser import launch

    profile = tmp_path / "automation"
    profile.mkdir()
    marker = profile / "lockfile"
    marker.touch()
    browser = runtime.DoudianPublishBrowser(user_data_dir=profile, sync_from_daily=False)
    monkeypatch.setattr(launch, "_launch_profile_busy", lambda path, *, isolated: not isolated)
    monkeypatch.setattr(runtime, "probe_cdp", lambda url: False)
    events = []
    monkeypatch.setattr(runtime, "ensure_chrome_cdp", lambda url, **kw: events.append(kw["user_data_dir"]))
    monkeypatch.setattr(browser, "_open_via_cdp", lambda url: browser)
    assert browser.open() is browser
    assert events == [profile] and marker.exists()


def test_busy_profile_waits_before_sync(monkeypatch, tmp_path):
    # 首次探测时 Chrome 正在启动，不能向正在使用的目录复制登录态。
    from taskhub_browser import launch

    (tmp_path / "Default").mkdir()
    profile = tmp_path / "automation"
    profile.mkdir()
    (profile / "lockfile").touch()
    browser = runtime.DoudianPublishBrowser(user_data_dir=profile, sync_from_daily=True)
    monkeypatch.setattr(launch, "_launch_profile_busy", lambda path, *, isolated: True)
    monkeypatch.setattr(runtime, "default_chrome_user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime, "sync_daily_default_profile", lambda path: pytest.fail("占用时不应同步"))
    results = iter([False, False, True])
    monkeypatch.setattr(runtime, "probe_cdp", lambda url, **kw: next(results))
    monkeypatch.setattr(browser, "_open_via_cdp", lambda url: browser)
    assert browser.open() is browser


def test_busy_profile_without_port_stops_before_sync(monkeypatch, tmp_path):
    # 持续占用时不能把调试端口超时当成可以抢占目录的依据。
    browser = runtime.DoudianPublishBrowser(user_data_dir=tmp_path, sync_from_daily=True)
    monkeypatch.setattr(runtime.launch, "_launch_profile_busy", lambda path, *, isolated: True)
    monkeypatch.setattr(runtime.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(runtime, "probe_cdp", lambda url, **kw: False)
    monkeypatch.setattr(runtime, "default_chrome_user_data_dir", lambda: pytest.fail("不应进入同步流程"))
    with pytest.raises(runtime.BrowserLoginError, match="仍被占用"):
        browser.open()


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
