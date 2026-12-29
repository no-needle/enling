"""验证天猫任务在发布站响应结束后采集浏览器 Cookie。"""

# SimpleNamespace 模拟 Playwright 页面的 request 属性和类目响应。
from types import SimpleNamespace

import pytest  # 用于检查登录失效时的异常。

from applications.tmall_publish.src.session import _capture_publish_session
from tmall import client, publish
from tmall.publish import category, category_page


@pytest.mark.parametrize("expired", [False, True])
def test_capture_orders_navigation_probe_and_export(monkeypatch, expired):
    steps = []
    url = "https://sell.publish.tmall.com/tmall/ai/category.htm"
    response = SimpleNamespace(
        url=url, ok=True, status=200,
        json=lambda: {"sessionExpired": True} if expired else {"success": True},
        dispose=lambda: steps.append("dispose"),
    )
    page = SimpleNamespace(url=url, request=SimpleNamespace(
        get=lambda *args, **kwargs: steps.append("browser-probe") or response,
    ))
    monkeypatch.setattr(category_page, "open_category_page", lambda page: steps.append("navigate") or {"url": url})
    monkeypatch.setattr(publish, "export_session_from_page", lambda page: steps.append("export") or {"path": "mock"})
    monkeypatch.setattr(client, "TmallClient", lambda: SimpleNamespace(load_session=lambda: steps.append("load")))
    monkeypatch.setattr(category, "list_category_children", lambda client: steps.append("http-probe"))
    if expired:
        with pytest.raises(publish.PublishError, match="sessionExpired"):
            _capture_publish_session(page)
        assert steps == ["navigate", "browser-probe", "dispose"] * 3
    else:
        assert _capture_publish_session(page) == {"path": "mock"}
        assert steps == ["navigate", "browser-probe", "dispose", "export", "load", "http-probe"]
