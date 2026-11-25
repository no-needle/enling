# -*- coding: utf-8 -*-
"""browser.listen 单测（不连真 Chrome；FakePage 模拟 wait_for_event）。"""

from __future__ import annotations

# threading / time：后台线程在 wait_for_event 阻塞期间 emit，模拟真实 CDP 流量到达。
import threading
import time

import pytest

from common.browser.listen import (
    BrowserListenError,
    BrowserListenTimeout,
    CapturedResponse,
    NetworkListener,
    parse_query,
    select_page,
)


class FakePage:
    """最小 Playwright Page 替身：on / remove_listener / wait_for_event / emit_*。"""

    def __init__(self):
        self._handlers = {"request": [], "response": []}
        self.url = "https://example.com/"

    def on(self, event, handler):
        self._handlers[event].append(handler)

    def remove_listener(self, event, handler):
        self._handlers[event].remove(handler)

    def emit_request(self, req):
        for h in list(self._handlers["request"]):
            h(req)

    def emit_response(self, resp):
        for h in list(self._handlers["response"]):
            h(resp)

    def wait_for_event(self, event, predicate=None, timeout=30000):
        """对齐 Playwright：timeout 为毫秒；超时抛 TimeoutError。

        单测里用另一线程 ``emit_*`` 唤醒；真 Playwright 则由调度器泵 CDP。
        """
        timeout_s = (timeout if timeout is not None else 30000) / 1000.0
        box: dict[str, object] = {}
        done = threading.Event()

        def handler(obj):
            ok = True
            if predicate is not None:
                ok = bool(predicate(obj))
            if ok:
                box["v"] = obj
                done.set()

        self.on(event, handler)
        try:
            if not done.wait(timeout_s):
                raise TimeoutError(
                    f'Timeout {timeout}ms exceeded while waiting for event "{event}"'
                )
            return box["v"]
        finally:
            self.remove_listener(event, handler)


class FakeRequest:
    def __init__(
        self,
        url,
        method="GET",
        headers=None,
        post_data=None,
        resource_type="xhr",
        frame_url=None,
    ):
        self.url = url
        self.method = method
        self.headers = headers or {}
        self.post_data = post_data
        self.resource_type = resource_type
        self.frame = (
            type("F", (), {"url": frame_url})() if frame_url is not None else None
        )


class FakeResponse:
    def __init__(self, url, status, headers, request):
        self.url = url
        self.status = status
        self.headers = headers
        self.request = request


def test_parse_query_basic():
    assert parse_query("https://ex.com/a?x=1&y=2") == {"x": "1", "y": "2"}


def test_parse_query_duplicate_key_last_wins():
    assert parse_query("https://ex.com/?a=1&a=2") == {"a": "2"}


def test_parse_query_empty():
    assert parse_query("https://ex.com/path") == {}


def test_timeout_is_listen_error():
    assert issubclass(BrowserListenTimeout, BrowserListenError)


def test_on_request_url_contains_and_regex():
    page = FakePage()
    lis = NetworkListener(page)
    lis.start()
    hit = []
    lis.on_request(
        lambda r: hit.append(r.url),
        url_contains="/api/",
        url_regex=r"orders$",
    )
    page.emit_request(FakeRequest("https://ex.com/api/orders"))
    page.emit_request(FakeRequest("https://ex.com/api/users"))
    page.emit_request(FakeRequest("https://ex.com/other/orders"))
    assert hit == ["https://ex.com/api/orders"]


def test_off_stops_callback():
    page = FakePage()
    lis = NetworkListener(page)
    lis.start()
    hit = []
    lid = lis.on_response(lambda r: hit.append(r.status), url_contains="/x")
    req = FakeRequest("https://ex.com/x")
    page.emit_response(FakeResponse("https://ex.com/x", 200, {}, req))
    assert hit == [200]
    lis.off(lid)
    page.emit_response(FakeResponse("https://ex.com/x", 201, {}, req))
    assert hit == [200]


def test_predicate_and_with_contains():
    page = FakePage()
    lis = NetworkListener(page)
    lis.start()
    hit = []
    lis.on_request(
        lambda r: hit.append(r.method),
        url_contains="/api/",
        predicate=lambda r: r.method == "POST",
    )
    page.emit_request(FakeRequest("https://ex.com/api/a", method="GET"))
    page.emit_request(FakeRequest("https://ex.com/api/a", method="POST"))
    assert hit == ["POST"]


def test_invalid_url_regex_raises_on_register():
    page = FakePage()
    lis = NetworkListener(page)
    with pytest.raises(BrowserListenError):
        lis.on_request(lambda r: None, url_regex="[")


def test_callback_exception_isolated():
    page = FakePage()
    lis = NetworkListener(page)
    lis.start()
    hit = []

    def bad(_r):
        raise RuntimeError("boom")

    lis.on_request(bad, url_contains="/api/")
    lis.on_request(lambda r: hit.append(r.url), url_contains="/api/")
    page.emit_request(FakeRequest("https://ex.com/api/ok"))
    assert hit == ["https://ex.com/api/ok"]


def test_wait_for_request_success():
    page = FakePage()
    lis = NetworkListener(page)

    def fire():
        time.sleep(0.05)
        page.emit_request(FakeRequest("https://ex.com/api/ping"))

    threading.Thread(target=fire, daemon=True).start()
    got = lis.wait_for_request(url_contains="/api/ping", timeout_s=2.0)
    assert got.url.endswith("/api/ping")


def test_wait_for_response_success():
    page = FakePage()
    lis = NetworkListener(page)
    req = FakeRequest("https://ex.com/api/order", method="POST")

    def fire():
        time.sleep(0.05)
        page.emit_response(FakeResponse("https://ex.com/api/order", 200, {"x": "1"}, req))

    threading.Thread(target=fire, daemon=True).start()
    got = lis.wait_for_response(url_contains="/api/order", timeout_s=2.0)
    assert isinstance(got, CapturedResponse)
    assert got.status == 200
    assert got.request.method == "POST"
    assert got.request.url.endswith("/api/order")


def test_wait_for_response_timeout():
    page = FakePage()
    lis = NetworkListener(page)
    with pytest.raises(BrowserListenTimeout):
        lis.wait_for_response(url_contains="/never", timeout_s=0.2)


class _P:
    def __init__(self, url):
        self.url = url


class _Ctx:
    def __init__(self, pages):
        self.pages = pages


class _Browser:
    def __init__(self, contexts):
        self.contexts = contexts


def test_select_page_by_contains():
    b = _Browser([_Ctx([_P("https://a.com/"), _P("https://b.com/app")])])
    page = select_page(b, url_contains="b.com")
    assert page.url == "https://b.com/app"


def test_select_page_missing_raises():
    b = _Browser([_Ctx([_P("https://a.com/")])])
    with pytest.raises(BrowserListenError):
        select_page(b, url_contains="nope")


def test_select_page_default_first():
    b = _Browser([_Ctx([_P("https://first/"), _P("https://second/")])])
    assert select_page(b).url == "https://first/"
