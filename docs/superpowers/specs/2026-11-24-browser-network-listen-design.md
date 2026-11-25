# browser 公共网络监听设计

日期：2026-11-24  
状态：已批准（用户确认公共通用监听；不绑抖店上架）  
范围：在 `browser/` 提供与业务无关的 Chrome / Playwright 网络请求·响应监听（回调 + `wait_for_*`）

## 目标

与现有 Cookie / CDP → session 能力并列，提供**可复用**的浏览器网络监听接口，供本仓任意业务（或脚本）使用。

- 运行时：**仅** Playwright；**主路径**为 `connect_over_cdp` 附着**已有用户数据**的真实 Chrome（非空白 launch）
- API：持续监听（`on_request` / `on_response`）+ 一次性等待（`wait_for_request` / `wait_for_response`）
- `wait_for_*` 使用 `page.wait_for_event`（同步 API 可泵 CDP）；禁止用 `threading.Event` 堵死调度线程
- 默认同时覆盖 **request 与 response**

## 非目标

- **不是**抖店上架专用；不内置 `msToken` / `a_bogus` / `set_risk_params` 等业务字段抽取
- 不做影刀 / 其它 RPA 的 `execute_js` 适配
- 不做裸 CDP `Network.*` 自管协议栈
- 不默认读取 response body（避免大包/二进制；后续可另加可选 API）
- 首期不做 CLI；用法写在 `browser/README.md`
- 不关闭用户 Chrome 进程；`close()` 只断开 Playwright 附着连接

业务侧若要解析特定 query/header，自行基于 `CapturedRequest.url` / `CapturedResponse.headers` 处理，或在业务包加薄适配。

## 方案选择

采用 **Playwright 事件封装**（`page.on("request"|"response")`）。

| 方案 | 结论 |
|------|------|
| A. Playwright 事件 | **采用**：与现有 `browser/cdp.py` 一致，过滤/超时易测 |
| B. 裸 CDP Network | 不采用：与 Playwright 重复 |
| C. 页内 hook XHR/fetch | 不采用：侵入页面；影刀场景才更需要 |

## 模块结构

```text
browser/
  cdp.py       # 现有：拉 Cookie（不变）
  listen.py    # 新增：NetworkListener + 数据类 + parse_query
  __init__.py  # 导出监听相关符号
  README.md    # 补充用法
tests/
  test_browser_listen.py
```

不单独拆 `query.py`：通用 `parse_query(url)` 放在 `listen.py` 即可。

## 数据模型

```python
@dataclass(frozen=True)
class CapturedRequest:
    url: str
    method: str
    headers: dict[str, str]   # 保持 Playwright 原样，不做强制小写规范化
    post_data: str | None
    resource_type: str        # xhr / fetch / document ...
    frame_url: str | None

@dataclass(frozen=True)
class CapturedResponse:
    url: str
    status: int
    headers: dict[str, str]
    request: CapturedRequest  # 关联的请求快照
```

## 对外 API

```python
class NetworkListener:
    def __init__(self, page: Any) -> None: ...

    @classmethod
    def connect_cdp(
        cls,
        cdp_url: str,
        *,
        url_contains: str | None = None,
    ) -> "NetworkListener":
        """connect_over_cdp → 选 page → 返回实例（尚未 start）。"""

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None:
        """卸事件；若由 connect_cdp 创建则断开附着（不杀 Chrome）。
        外部传入的 page：默认不关 browser。"""

    def on_request(
        self,
        callback,
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedRequest], bool] | None = None,
    ) -> str:
        """注册回调，返回 listener_id。"""

    def on_response(
        self,
        callback,
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedResponse], bool] | None = None,
    ) -> str: ...

    def off(self, listener_id: str) -> None: ...

    def wait_for_request(
        self,
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedRequest], bool] | None = None,
        timeout_s: float = 30.0,
    ) -> CapturedRequest: ...

    def wait_for_response(
        self,
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedResponse], bool] | None = None,
        timeout_s: float = 30.0,
    ) -> CapturedResponse: ...
```

### 过滤与超时

- 同时给出的 `url_contains` / `url_regex` / `predicate` 为 **AND**
- `wait_for_*`：`page.wait_for_event` + 过滤谓词 → 命中返回 → 超时抛 `BrowserListenTimeout`
- 调用 `wait_for_*` 时若尚未 `start()`，自动 `start()`（便于同页 `on_*` 一并生效）
- 须先挂 wait，再在同线程驱动页面或在已附着的真实 Chrome 里手动操作

### 通用工具

```python
def parse_query(url: str) -> dict[str, str]:
    """解析 URL query；重复 key 后者覆盖。与具体业务无关。"""
```

## 错误类型

| 异常 | 说明 |
|------|------|
| `BrowserListenError` | 无 page、CDP 失败、未装 playwright、选页失败等 |
| `BrowserListenTimeout` | `wait_for_*` 超时；继承 `BrowserListenError` |

与 `BrowserSessionError` 并列，不混用。

## Page 选择（`connect_cdp`）

1. `chromium.connect_over_cdp(cdp_url)`
2. 需要至少一个 context；否则报错
3. 若 `url_contains`：在所有 context 的 pages 中找 `page.url` 含该子串的第一个；找不到则报错（**不**擅自 `new_page`）
4. 未传 `url_contains`：第一个 context 的第一个 page（无 page 则报错，不新建）

也可直接 `NetworkListener(page)` 使用调用方已有的 Playwright `Page`。

## 用法示意（业务无关）

```python
from browser import NetworkListener, parse_query

listener = NetworkListener.connect_cdp(
    "http://127.0.0.1:9222",
    url_contains="example.com",
)
listener.start()

# 持续回调
listener.on_response(
    lambda r: print(r.status, r.url),
    url_contains="/api/",
)

# 或阻塞等到一条
resp = listener.wait_for_response(url_contains="/api/orders", timeout_s=60)
print(resp.status, parse_query(resp.url))

listener.close()
```

## 与其它模块边界

| 模块 | 职责 |
|------|------|
| `browser.listen` | 监听、过滤、wait、`parse_query` |
| `browser.cdp` | 仅 Cookie |
| 各业务包 | 自行解释 URL/headers，写入各自 Client / Session |

## 测试计划

- 单测（mock Page / 假事件对象，不连真 Chrome）：过滤 AND 组合、`parse_query`、超时异常、`off` 后不再回调
- 手工（可选）：CDP 附着任意站点，验证 `wait_for_response`

## 交付清单

1. `browser/listen.py`
2. 更新 `browser/__init__.py`、`browser/README.md`
3. `tests/test_browser_listen.py`

## 已定决策摘要

- 方案 A：Playwright `request`/`response` 事件
- 持续监听 + `wait_for_*`
- 仅 Chrome / Playwright
- **公共通用能力**，不绑定任一业务上架/签名流程
- 无业务向 `extract_risk_params`；业务自行解析
