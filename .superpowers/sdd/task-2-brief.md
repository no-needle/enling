### Task 2: 数据类 + 过滤器 + 回调注册（假 Page）

**Files:**
- Modify: `browser/listen.py`
- Modify: `tests/test_browser_listen.py`

**Interfaces:**
- Consumes: `BrowserListenError`（Task 1）
- Produces:
  - `@dataclass(frozen=True) class CapturedRequest`
  - `@dataclass(frozen=True) class CapturedResponse`
  - `NetworkListener.__init__(page)`
  - `start()` / `stop()` / `on_request` / `on_response` / `off`
  - 内部 `_matches_url(url, url_contains, url_regex) -> bool`

假 Page 约定（单测）：

```python
class FakePage:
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


class FakeRequest:
    def __init__(self, url, method="GET", headers=None, post_data=None, resource_type="xhr", frame_url=None):
        self.url = url
        self.method = method
        self.headers = headers or {}
        self.post_data = post_data
        self.resource_type = resource_type
        self.frame = type("F", (), {"url": frame_url})() if frame_url is not None else None


class FakeResponse:
    def __init__(self, url, status, headers, request):
        self.url = url
        self.status = status
        self.headers = headers
        self.request = request
```

- [ ] **Step 1: 写失败单测**

追加到 `tests/test_browser_listen.py`：

```python
from browser.listen import CapturedRequest, NetworkListener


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
```

- [ ] **Step 2: 跑测确认失败**

Run: `pytest tests/test_browser_listen.py::test_on_request_url_contains_and_regex -v`  
Expected: FAIL（`NetworkListener` / `CapturedRequest` 未定义）

- [ ] **Step 3: 实现数据类、匹配、Listener 回调路径**

在 `browser/listen.py` 追加（保持 Task 1 已有内容）：

```python
from dataclasses import dataclass
from typing import Any, Callable
import re
import uuid

@dataclass(frozen=True)
class CapturedRequest:
    url: str
    method: str
    headers: dict[str, str]
    post_data: str | None
    resource_type: str
    frame_url: str | None


@dataclass(frozen=True)
class CapturedResponse:
    url: str
    status: int
    headers: dict[str, str]
    request: CapturedRequest


def _match_url(
    url: str,
    *,
    url_contains: str | None,
    url_regex: str | None,
) -> bool:
    if url_contains is not None and url_contains not in url:
        return False
    if url_regex is not None and re.search(url_regex, url) is None:
        return False
    return True


def _capture_request(req: Any) -> CapturedRequest:
    frame = getattr(req, "frame", None)
    frame_url = getattr(frame, "url", None) if frame is not None else None
    headers = dict(getattr(req, "headers", {}) or {})
    return CapturedRequest(
        url=str(req.url),
        method=str(getattr(req, "method", "") or ""),
        headers=headers,
        post_data=getattr(req, "post_data", None),
        resource_type=str(getattr(req, "resource_type", "") or ""),
        frame_url=frame_url,
    )


def _capture_response(resp: Any) -> CapturedResponse:
    req = _capture_request(resp.request)
    headers = dict(getattr(resp, "headers", {}) or {})
    return CapturedResponse(
        url=str(resp.url),
        status=int(resp.status),
        headers=headers,
        request=req,
    )


class NetworkListener:
    def __init__(self, page: Any) -> None:
        if page is None:
            raise BrowserListenError("page 不能为空")
        self._page = page
        self._started = False
        self._owns_connection = False
        self._pw = None
        self._browser = None
        self._req_hook = None
        self._resp_hook = None
        # id -> (kind, callback, filters)
        self._subs: dict[str, tuple[str, Callable, dict[str, Any]]] = {}

    def start(self) -> None:
        if self._started:
            return
        self._req_hook = self._on_pw_request
        self._resp_hook = self._on_pw_response
        self._page.on("request", self._req_hook)
        self._page.on("response", self._resp_hook)
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        try:
            self._page.remove_listener("request", self._req_hook)
            self._page.remove_listener("response", self._resp_hook)
        except Exception:
            pass
        self._req_hook = None
        self._resp_hook = None
        self._started = False

    def on_request(
        self,
        callback: Callable[[CapturedRequest], Any],
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedRequest], bool] | None = None,
    ) -> str:
        return self._add_sub(
            "request",
            callback,
            url_contains=url_contains,
            url_regex=url_regex,
            predicate=predicate,
        )

    def on_response(
        self,
        callback: Callable[[CapturedResponse], Any],
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedResponse], bool] | None = None,
    ) -> str:
        return self._add_sub(
            "response",
            callback,
            url_contains=url_contains,
            url_regex=url_regex,
            predicate=predicate,
        )

    def off(self, listener_id: str) -> None:
        self._subs.pop(listener_id, None)

    def _add_sub(self, kind, callback, **filters) -> str:
        lid = uuid.uuid4().hex
        self._subs[lid] = (kind, callback, filters)
        return lid

    def _on_pw_request(self, req: Any) -> None:
        captured = _capture_request(req)
        for kind, cb, filters in list(self._subs.values()):
            if kind != "request":
                continue
            if not _match_url(
                captured.url,
                url_contains=filters.get("url_contains"),
                url_regex=filters.get("url_regex"),
            ):
                continue
            pred = filters.get("predicate")
            if pred is not None and not pred(captured):
                continue
            cb(captured)

    def _on_pw_response(self, resp: Any) -> None:
        captured = _capture_response(resp)
        for kind, cb, filters in list(self._subs.values()):
            if kind != "response":
                continue
            if not _match_url(
                captured.url,
                url_contains=filters.get("url_contains"),
                url_regex=filters.get("url_regex"),
            ):
                continue
            pred = filters.get("predicate")
            if pred is not None and not pred(captured):
                continue
            cb(captured)
```

（`close` / `wait_for_*` / `connect_cdp` 留到后续 Task，本 Task 测回调即可。）

- [ ] **Step 4: 跑测通过**

Run: `pytest tests/test_browser_listen.py -v`  
Expected: Task 1+2 相关用例 PASS

---
