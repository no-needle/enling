# Browser Network Listen Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `browser/` 提供与业务无关的 Playwright 网络 request/response 监听（回调 + `wait_for_*`）。

**Architecture:** `NetworkListener` 包装 Playwright `page.on("request"|"response")`；过滤器（url_contains / url_regex / predicate 为 AND）；`wait_for_*` 用临时回调 + `threading.Event` 阻塞；`connect_cdp` 附着 Chrome 并按规则选 page。单测用假 Page，不连真浏览器。

**Tech Stack:** Python 3.10+、Playwright（可选依赖，与 `cdp.py` 一致）、pytest、标准库 `dataclasses` / `re` / `threading` / `urllib.parse` / `uuid`。

**Spec:** `docs/superpowers/specs/2026-11-24-browser-network-listen-design.md`

## Global Constraints

- 简体中文讲解型注释（AGENTS.md：模块 docstring、第三方/标准库 import 说明、关键分支）
- **公共通用能力**：禁止内置任何业务签名/风控字段抽取（无 `msToken`/`a_bogus`/`extract_risk_params`）
- 仅 Playwright / Chrome CDP；不做影刀适配
- 不默认读 response body；首期无 CLI
- `close()` 不杀用户 Chrome 进程
- 用户未明确要求时**不要** `git commit`（本仓用户规则优先于计划里的 commit 习惯）

---

## File map

| 文件 | 职责 |
|------|------|
| `browser/listen.py` | 异常、数据类、`parse_query`、`NetworkListener` |
| `browser/__init__.py` | 导出新符号 |
| `browser/README.md` | 补充监听用法 |
| `tests/test_browser_listen.py` | mock 单测 |
| `docs/superpowers/specs/2026-11-24-browser-network-listen-design.md` | 状态改为已批准 |

---

### Task 1: `parse_query` + 异常类型（TDD）

**Files:**
- Create: `browser/listen.py`
- Create: `tests/test_browser_listen.py`
- Modify: `docs/superpowers/specs/2026-11-24-browser-network-listen-design.md`（状态 → 已批准）

**Interfaces:**
- Produces:
  - `class BrowserListenError(Exception)`
  - `class BrowserListenTimeout(BrowserListenError)`
  - `def parse_query(url: str) -> dict[str, str]`

- [ ] **Step 1: 写失败单测**

在 `tests/test_browser_listen.py`：

```python
# -*- coding: utf-8 -*-
"""browser.listen 单测（不连真 Chrome）。"""

from __future__ import annotations

import pytest

from browser.listen import BrowserListenError, BrowserListenTimeout, parse_query


def test_parse_query_basic():
    assert parse_query("https://ex.com/a?x=1&y=2") == {"x": "1", "y": "2"}


def test_parse_query_duplicate_key_last_wins():
    assert parse_query("https://ex.com/?a=1&a=2") == {"a": "2"}


def test_parse_query_empty():
    assert parse_query("https://ex.com/path") == {}


def test_timeout_is_listen_error():
    assert issubclass(BrowserListenTimeout, BrowserListenError)
```

- [ ] **Step 2: 跑测确认失败**

Run: `pytest tests/test_browser_listen.py::test_parse_query_basic -v`  
Expected: FAIL（`ModuleNotFoundError` 或 import 失败）

- [ ] **Step 3: 最小实现**

创建 `browser/listen.py`（完整模块骨架中本 Task 只要求下列符号可导入；后续 Task 往同一文件追加）：

```python
# -*- coding: utf-8 -*-
"""Playwright 页面网络请求/响应监听（业务无关公共能力）。

职责
----
包装 page.on(\"request\"|\"response\"），提供过滤回调与 wait_for_*。
不解析任何业务签名字段；调用方自行读 url/headers。

知识点
------
- Playwright Request/Response 事件在发出/返回时触发
- wait 用 threading.Event，便于单测注入假事件

标准库 / 第三方
--------------
- dataclasses：不可变快照
- re / threading / time / uuid / urllib.parse：过滤、等待、id、query
- typing：回调与 Page 标注（Page 用 Any，避免强制安装 playwright 才能 import 本模块）
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse


class BrowserListenError(Exception):
    """浏览器网络监听失败（连接、选页、未 start 等）。"""


class BrowserListenTimeout(BrowserListenError):
    """wait_for_request / wait_for_response 超时。"""


def parse_query(url: str) -> dict[str, str]:
    """解析 URL query；重复 key 取最后一个。与业务无关。"""
    raw = parse_qs(urlparse(url).query, keep_blank_values=True)
    return {k: (v[-1] if v else "") for k, v in raw.items()}
```

- [ ] **Step 4: 跑测通过**

Run: `pytest tests/test_browser_listen.py -v -k parse_query or timeout_is`  
Expected: PASS

- [ ] **Step 5: 更新 spec 状态为「已批准」**（一行修改即可）

---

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

### Task 3: `wait_for_request` / `wait_for_response`

**Files:**
- Modify: `browser/listen.py`
- Modify: `tests/test_browser_listen.py`

**Interfaces:**
- Consumes: `on_request` / `on_response` / `off` / `start`（Task 2）
- Produces:
  - `wait_for_request(*, url_contains=None, url_regex=None, predicate=None, timeout_s=30.0) -> CapturedRequest`
  - `wait_for_response(*, ...) -> CapturedResponse`
  - 未 start 时自动 `start()`；超时抛 `BrowserListenTimeout`

- [ ] **Step 1: 写失败单测**

```python
import threading
import time

from browser.listen import BrowserListenTimeout


def test_wait_for_request_success():
    page = FakePage()
    lis = NetworkListener(page)

    def fire():
        time.sleep(0.05)
        page.emit_request(FakeRequest("https://ex.com/api/ping"))

    threading.Thread(target=fire, daemon=True).start()
    got = lis.wait_for_request(url_contains="/api/ping", timeout_s=2.0)
    assert got.url.endswith("/api/ping")


def test_wait_for_response_timeout():
    page = FakePage()
    lis = NetworkListener(page)
    with pytest.raises(BrowserListenTimeout):
        lis.wait_for_response(url_contains="/never", timeout_s=0.2)
```

- [ ] **Step 2: 跑测确认失败**

Run: `pytest tests/test_browser_listen.py::test_wait_for_response_timeout -v`  
Expected: FAIL（方法不存在）

- [ ] **Step 3: 实现 wait**

```python
import threading
import time

def wait_for_request(self, *, url_contains=None, url_regex=None, predicate=None, timeout_s=30.0) -> CapturedRequest:
    if not self._started:
        self.start()
    done = threading.Event()
    box: dict[str, CapturedRequest] = {}

    def _cb(r: CapturedRequest) -> None:
        box["v"] = r
        done.set()

    lid = self.on_request(
        _cb,
        url_contains=url_contains,
        url_regex=url_regex,
        predicate=predicate,
    )
    try:
        if not done.wait(timeout=timeout_s):
            raise BrowserListenTimeout(
                f"wait_for_request 超时（{timeout_s}s）"
                f" url_contains={url_contains!r} url_regex={url_regex!r}"
            )
        return box["v"]
    finally:
        self.off(lid)


def wait_for_response(self, *, url_contains=None, url_regex=None, predicate=None, timeout_s=30.0) -> CapturedResponse:
    if not self._started:
        self.start()
    done = threading.Event()
    box: dict[str, CapturedResponse] = {}

    def _cb(r: CapturedResponse) -> None:
        box["v"] = r
        done.set()

    lid = self.on_response(
        _cb,
        url_contains=url_contains,
        url_regex=url_regex,
        predicate=predicate,
    )
    try:
        if not done.wait(timeout=timeout_s):
            raise BrowserListenTimeout(
                f"wait_for_response 超时（{timeout_s}s）"
                f" url_contains={url_contains!r} url_regex={url_regex!r}"
            )
        return box["v"]
    finally:
        self.off(lid)
```

注意：Playwright 同步 API 通常在同一线程派发事件；单测用另一线程 `emit_*` 模拟。真浏览器场景下，调用方应在**别的线程/时机**触发导航或操作，或先挂 `wait` 再操作（文档说明）。

- [ ] **Step 4: 跑测通过**

Run: `pytest tests/test_browser_listen.py -v`  
Expected: PASS

---

### Task 4: `connect_cdp` + `close` + 导出与文档

**Files:**
- Modify: `browser/listen.py`
- Modify: `browser/__init__.py`
- Modify: `browser/README.md`
- Modify: `tests/test_browser_listen.py`（选页逻辑用纯函数测，避免真 CDP）

**Interfaces:**
- Produces:
  - `def select_page(browser, *, url_contains: str | None = None) -> Any`（可测纯函数）
  - `NetworkListener.connect_cdp(cdp_url, *, url_contains=None) -> NetworkListener`
  - `NetworkListener.close() -> None`
  - `__init__.py` 导出：`BrowserListenError`, `BrowserListenTimeout`, `CapturedRequest`, `CapturedResponse`, `NetworkListener`, `parse_query`

- [ ] **Step 1: 写选页单测**

```python
from browser.listen import BrowserListenError, select_page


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
```

- [ ] **Step 2: 实现 `select_page` / `connect_cdp` / `close`**

```python
def select_page(browser: Any, *, url_contains: str | None = None) -> Any:
    contexts = list(getattr(browser, "contexts", []) or [])
    if not contexts:
        raise BrowserListenError("CDP 浏览器没有可用 context，请先打开网页。")
    if url_contains:
        for ctx in contexts:
            for page in list(ctx.pages):
                if url_contains in (page.url or ""):
                    return page
        raise BrowserListenError(
            f"未找到 url 含 {url_contains!r} 的 page；请先打开目标站点。"
        )
    pages = list(contexts[0].pages)
    if not pages:
        raise BrowserListenError("当前 context 没有 page；请先打开网页。")
    return pages[0]


@classmethod
def connect_cdp(cls, cdp_url: str, *, url_contains: str | None = None) -> "NetworkListener":
    url = (cdp_url or "").strip()
    if not url:
        raise BrowserListenError("未设置 CDP 地址（如 http://127.0.0.1:9222）")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise BrowserListenError("缺少 playwright。请执行: pip install playwright") from exc
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.connect_over_cdp(url)
    except Exception as exc:
        pw.stop()
        raise BrowserListenError(f"无法连接 CDP {url!r}: {exc}") from exc
    try:
        page = select_page(browser, url_contains=url_contains)
    except BrowserListenError:
        browser.close()
        pw.stop()
        raise
    lis = cls(page)
    lis._owns_connection = True
    lis._pw = pw
    lis._browser = browser
    return lis


def close(self) -> None:
    self.stop()
    if self._owns_connection:
        try:
            if self._browser is not None:
                self._browser.close()
        finally:
            if self._pw is not None:
                self._pw.stop()
        self._browser = None
        self._pw = None
        self._owns_connection = False
```

- [ ] **Step 3: 更新 `__init__.py` 导出**

```python
from .listen import (
    BrowserListenError,
    BrowserListenTimeout,
    CapturedRequest,
    CapturedResponse,
    NetworkListener,
    parse_query,
)

# 并入 __all__
```

- [ ] **Step 4: README 增加「网络监听」小节**（通用 example.com 示例，禁止抖店专用表述）

- [ ] **Step 5: 全量单测**

Run: `pytest tests/test_browser_listen.py -v`  
Expected: 全部 PASS

---

## Spec coverage checklist

| Spec 项 | Task |
|---------|------|
| `CapturedRequest` / `CapturedResponse` | 2 |
| `on_request` / `on_response` / `off` | 2 |
| 过滤 AND | 2 |
| `wait_for_*` + 自动 start + 超时 | 3 |
| `parse_query` | 1 |
| `BrowserListenError` / `BrowserListenTimeout` | 1、3 |
| `connect_cdp` 选页规则 / 不 new_page | 4 |
| `close` 不杀 Chrome | 4 |
| 无业务 risk 抽取 / 无 CLI | 全计划遵守 |
| README + `__init__` 导出 | 4 |
| 单测不连真 Chrome | 1–4 |

## Placeholder scan

无 TBD /「稍后实现」；步骤含具体代码与命令。

## Type consistency

- `CapturedRequest` / `CapturedResponse` 字段名与 spec 一致
- `wait_for_*` 参数名与 `on_*` 过滤器一致
- `select_page(browser, *, url_contains=None)` 供 `connect_cdp` 与单测共用
