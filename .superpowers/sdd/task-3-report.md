# Task 3 报告：`wait_for_request` / `wait_for_response`

## 状态

**完成（GREEN）** — 按 TDD 先加单测再实现，全部通过。

## 提交

无（按约束未 git commit）。

## 变更文件

| 文件 | 说明 |
|------|------|
| `browser/listen.py` | 新增 `threading` 导入；`NetworkListener.wait_for_request`、`wait_for_response` |
| `tests/test_browser_listen.py` | 新增 `test_wait_for_request_success`、`test_wait_for_response_timeout` |

## 实现要点

1. **自动 start**：`wait_for_*` 在 `not self._started` 时调用 `self.start()`，调用方无需先手动 start。
2. **等待机制**：`threading.Event` + 局部 `box` dict；`on_request`/`on_response` 注册一次性回调，首条匹配即 `done.set()`。
3. **清理**：`finally` 中 `self.off(lid)`，避免临时订阅泄漏。
4. **超时**：`done.wait(timeout=timeout_s)` 为假时抛 `BrowserListenTimeout`，消息含 `timeout_s` 与过滤参数。
5. **过滤**：复用既有 `on_request`/`on_response` 的 `url_contains`、`url_regex`、`predicate`。

## TDD 过程

| 阶段 | 命令 | 结果 |
|------|------|------|
| RED | `pytest tests/test_browser_listen.py::test_wait_for_response_timeout -v` | `AttributeError: ... wait_for_response` |
| GREEN | `pytest tests/test_browser_listen.py -v` | **9 passed** in ~0.30s |

## 测试摘要

- `test_wait_for_request_success`：子线程 `sleep(0.05)` 后 `emit_request`，主线程 `wait_for_request(url_contains="/api/ping")` 拿到 URL。
- `test_wait_for_response_timeout`：无匹配响应，`timeout_s=0.2` 触发 `BrowserListenTimeout`。

既有 7 条用例未回归。

## 使用注意（对齐 brief）

- Playwright 同步 API 常在单线程派发；生产环境应先挂 `wait_for_*` 再导航/点击，或由其它线程驱动页面。
- 单测用 `FakePage` + 后台线程 `emit_*` 模拟异步到达。

## 未做范围（Task 4）

- `connect_cdp` / `select_page` / `close`
- `README` / `browser/__init__.py` 导出

## 风险与关注点

1. **竞态**：若在 `wait` 注册前请求已发生，会等到下一条或超时；文档需说明「先 wait 后操作」。
2. **多匹配**：只返回**首条**匹配，后续同 URL 请求由临时订阅已 `off`，不会重复唤醒。
3. **跨线程**：`Event` 对 Playwright 回调线程安全；真机场景需避免在回调里做重入 `wait_for_*` 同一 listener 的死锁（当前未加防护，属调用方职责）。

## 验证命令

```powershell
Set-Location d:\spider\p1
python -m pytest tests/test_browser_listen.py -v
```