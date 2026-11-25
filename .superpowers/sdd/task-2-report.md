# Task 2 报告：数据类 + 过滤器 + 回调注册（假 Page）

## 状态

**完成** — `NetworkListener`、快照数据类、URL/谓词过滤与 `off` 注销已实现；未触及 `wait_for_*` / `connect_cdp` / `close`（留给 Task 3/4）。

## 变更文件

| 文件 | 说明 |
|------|------|
| `browser/listen.py` | 追加 `CapturedRequest` / `CapturedResponse`、`NetworkListener`、`_match_url` / `_capture_*`；保留 Task 1 符号 |
| `tests/test_browser_listen.py` | 追加 `FakePage` / `FakeRequest` / `FakeResponse` 与 3 个回调过滤用例 |

## TDD

### RED（Step 2）

```text
python -m pytest tests/test_browser_listen.py::test_on_request_url_contains_and_regex -v
```

```text
ImportError: cannot import name 'CapturedRequest' from 'browser.listen'
ERROR tests/test_browser_listen.py
```

### GREEN（Step 4）

```text
python -m pytest tests/test_browser_listen.py -v
```

```text
7 passed in 0.04s
```

用例列表：

- Task 1：`test_parse_query_*`（3）、`test_timeout_is_listen_error`（1）
- Task 2：`test_on_request_url_contains_and_regex`、`test_off_stops_callback`、`test_predicate_and_with_contains`

## 设计要点

1. **不可变快照**：`frozen=True` dataclass，避免 Playwright 对象在异步回调中被改写。
2. **过滤顺序**：先 `url_contains`，再 `url_regex`，最后可选 `predicate`；与 brief 一致。
3. **假 Page 契约**：`page.on` / `remove_listener` + `emit_request` / `emit_response`，与 Playwright API 形状对齐，便于单测不装浏览器。
4. **占位字段**：`NetworkListener` 内 `_owns_connection` / `_pw` / `_browser` 为后续 CDP 连接 Task 预留，本 Task 不使用。

## 注释规范

新增标准库导入（`dataclasses`、`re`、`uuid`、`typing`）均按 AGENTS.md 在 import 区写用途说明；关键路径（`start`/`stop`、事件入口）有简短中文 docstring。

## Git

按约束：**未提交**。

## 风险 / 后续

- `stop()` 中 `remove_listener` 异常被吞掉，真 Playwright 若钩子不一致可能静默泄漏订阅（Task 3/4 可加强日志或严格校验）。
- `wait_for_*` 尚未实现，订阅仅支持主动回调模式。

## Commits

无。