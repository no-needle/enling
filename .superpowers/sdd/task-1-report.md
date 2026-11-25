# Task 1 报告：`parse_query` + 异常类型

## 状态

**DONE**

## 交付物

| 文件 | 动作 |
|------|------|
| `browser/listen.py` | 新建：`BrowserListenError`、`BrowserListenTimeout`、`parse_query` |
| `tests/test_browser_listen.py` | 新建：4 个单测（与 brief 一致） |
| `docs/superpowers/specs/2026-11-24-browser-network-listen-design.md` | 设计稿已为「已批准」，无需再改 |

## TDD 证据

### Step 2 — RED（实现前）

命令：

```text
python -m pytest tests/test_browser_listen.py::test_parse_query_basic -v
```

相关输出：

```text
ERROR collecting tests/test_browser_listen.py
...
    from browser.listen import BrowserListenError, BrowserListenTimeout, parse_query
E   ModuleNotFoundError: No module named 'browser.listen'. Did you mean: 'browser.session'?
```

说明：本环境无全局 `pytest` 可执行文件，使用 `python -m pytest`；失败原因与 brief 预期一致（模块不存在）。

### Step 4 — GREEN（最小实现后）

命令：

```text
python -m pytest tests/test_browser_listen.py -v -k "parse_query or timeout_is"
```

相关输出：

```text
collected 4 items
tests/test_browser_listen.py::test_parse_query_basic PASSED              [ 25%]
tests/test_browser_listen.py::test_parse_query_duplicate_key_last_wins PASSED [ 50%]
tests/test_browser_listen.py::test_parse_query_empty PASSED              [ 75%]
tests/test_browser_listen.py::test_timeout_is_listen_error PASSED        [100%]
============================== 4 passed in 0.03s ===============================
```

## 实现说明

- `parse_query`：对 `urlparse(url).query` 使用 `parse_qs(..., keep_blank_values=True)`，每个 key 取列表最后一项，重复 key 后值覆盖前值。
- 异常：`BrowserListenTimeout` 继承 `BrowserListenError`，供后续 `wait_for_*` 抛出。
- 注释：模块顶 docstring 与 `urllib.parse` 导入处按 `AGENTS.md` 增加讲解型注释；后续 Task 将在同文件追加监听实现。

## 自检

- [x] 仅 Task 1 范围，未实现 `NetworkListener`
- [x] 测试用例与 brief 逐字一致
- [x] 未 git commit
- [x] 无真实凭据或敏感输出

## Commits

无（按用户规则未提交）。

## 疑虑

无。