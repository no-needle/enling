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
