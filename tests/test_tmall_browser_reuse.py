"""验证天猫浏览器复用和标签去重，不启动真实 Chrome。"""

# SimpleNamespace 用现有属性模拟 CDP 页面。
from types import SimpleNamespace

# pytest：断言浏览器目录被占用时的业务错误。
import pytest

from tmall.browser import runtime
from tmall.browser.runtime import _select_tmall_page


def test_existing_cdp_does_not_start_chrome(monkeypatch):
    monkeypatch.setattr(runtime, "probe_cdp", lambda url: True)
    monkeypatch.setattr(
        runtime,
        "ensure_automation_chrome_cdp",
        lambda *args, **kwargs: pytest.fail("重复启动 Chrome"),
    )
    runtime._ensure_tmall_browser("http://127.0.0.1:9222")


def test_fresh_device_uses_shared_automation_profile(monkeypatch, tmp_path):
    profile = tmp_path / ".chrome_automation_profile"
    calls = []
    monkeypatch.setattr(runtime, "probe_cdp", lambda url: False)
    monkeypatch.setattr(runtime, "automation_user_data_dir", lambda: profile)
    monkeypatch.setattr(
        runtime,
        "ensure_automation_chrome_cdp",
        lambda url, **kwargs: calls.append({"url": url, **kwargs}) or {"ok": True},
    )
    runtime._ensure_tmall_browser("http://127.0.0.1:9222")
    assert calls == [{"url": "http://127.0.0.1:9222"}]


def test_locked_profile_without_cdp_does_not_start_chrome(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "probe_cdp", lambda url: False)
    monkeypatch.setattr(runtime, "automation_user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime, "chrome_profile_locked", lambda profile: True)
    monkeypatch.setattr(
        runtime,
        "ensure_automation_chrome_cdp",
        lambda *args, **kwargs: pytest.fail("启动占用中的目录"),
    )
    with pytest.raises(runtime.BrowserLoginError, match="目录已被占用"):
        runtime._ensure_tmall_browser("http://127.0.0.1:9222")


def test_reuse_workbench_and_close_duplicate_tmall_tab():
    closed = []
    workbench = SimpleNamespace(url="https://myseller.taobao.com/", is_closed=lambda: False)
    publish = SimpleNamespace(url="https://sell.publish.tmall.com/", is_closed=lambda: False,
                              close=lambda: closed.append("publish"))
    other = SimpleNamespace(url="https://fxg.jinritemai.com/", is_closed=lambda: False)
    assert _select_tmall_page(SimpleNamespace(pages=[other, publish, workbench])) is workbench
    assert closed == ["publish"]


def test_reuse_empty_tab_before_opening_new_page():
    blank = SimpleNamespace(url="about:blank", is_closed=lambda: False)
    assert _select_tmall_page(SimpleNamespace(pages=[blank])) is blank
    assert _select_tmall_page(SimpleNamespace(pages=[], new_page=lambda: blank)) is blank
