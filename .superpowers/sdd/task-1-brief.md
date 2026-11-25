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
