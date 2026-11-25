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
