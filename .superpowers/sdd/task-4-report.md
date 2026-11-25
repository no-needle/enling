# Task 4 报告：`connect_cdp` + `close` + 导出与文档

## 状态

**完成**

## 提交

无（按约束未执行 git commit）

## 实现摘要

### 1. `select_page(browser, *, url_contains=None)`

- 位置：`browser/listen.py`
- 遍历 `browser.contexts` 与 `ctx.pages`
- `url_contains` 有值时：子串匹配 `page.url`，未找到抛 `BrowserListenError`
- 无 `url_contains`：取首 context 的首个 page
- 空 context / 空 pages 均有明确中文错误信息

### 2. `NetworkListener.connect_cdp(cdp_url, *, url_contains=None)`

- `@classmethod`，懒加载 `playwright.sync_api.sync_playwright`
- 空 CDP URL、ImportError、`connect_over_cdp` 失败、选页失败均有清理（`browser.close` / `pw.stop`）并包装为 `BrowserListenError`
- 成功时设置 `_owns_connection=True`、`_pw`、`_browser`

### 3. `NetworkListener.close()`

- 先 `stop()` 摘除 page 钩子
- 仅当 `_owns_connection` 时关闭 browser 并 `pw.stop()`，重置占位字段

### 4. `browser/__init__.py`

- 包 docstring 增补「网络监听」一句
- 导出：`BrowserListenError`, `BrowserListenTimeout`, `CapturedRequest`, `CapturedResponse`, `NetworkListener`, `parse_query`
- 原有 session/cookie/CDP 导出未改动

### 5. `browser/README.md`

- 新增「网络监听」小节：example.com / `/api/data` 示例
- 无抖店、a_bogus、msToken 等业务表述
- 模块表增加 `listen.py`

## 测试

命令：`python -m pytest tests/test_browser_listen.py -v`

| 结果 | 数量 |
|------|------|
| PASSED | 12 |
| FAILED | 0 |

新增用例：

- `test_select_page_by_contains`
- `test_select_page_missing_raises`
- `test_select_page_default_first`

`connect_cdp` / `close` 未做集成测（需真 CDP），逻辑与 brief 一致，选页路径已由单测覆盖。

## 变更文件

- `browser/listen.py` — `select_page`, `connect_cdp`, `close`
- `browser/__init__.py` — 导出与 docstring
- `browser/README.md` — 网络监听文档
- `tests/test_browser_listen.py` — 选页单测

## 风险与后续

- `connect_cdp` 在 Windows 默认 Chrome 用户目录下可能仍无法连接（与现有 `cdp.py` 文档一致）；监听场景需非默认 `--user-data-dir` + 调试端口，或用户自行保证 9222 可用
- 可考虑后续 Task 增加 `connect_cdp` 的 mock 单测（monkeypatch `sync_playwright`）

## 验收对照 brief

| 项 | 完成 |
|----|------|
| `select_page` + 单测 | ✓ |
| `connect_cdp` / `close` | ✓ |
| `__init__.py` 导出 | ✓ |
| README 通用示例 | ✓ |
| `pytest tests/test_browser_listen.py -v` 全绿 | ✓ |

## Fix

文档澄清：`NetworkListener.close()` 在 `connect_cdp` 所有权下，Playwright `browser.close()` 仅断开 CDP 附着，不结束用户 Chrome 进程（与 `browser/cdp.py` 一致）。

**测试**（`python -m pytest tests/test_browser_listen.py -v`）：

| 结果 | 数量 |
|------|------|
| PASSED | 12 |
| FAILED | 0 |

变更：`browser/listen.py`（`close()` docstring + 行内注释）、`browser/README.md`（网络监听小节）。无行为改动；未 git commit。