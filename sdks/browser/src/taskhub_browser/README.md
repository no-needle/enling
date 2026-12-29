# browser — 浏览器公共能力

与 `feishu/` 一样可多项目复用。本期提供：**Cookie / CDP → 通用 session.json**。  
后续可在此包继续加其它浏览器相关方法。

## 安装

在仓库根目录（与本仓库其它包相同）：

```bash
pip install -r requirements.txt
# CDP 需要：pip install playwright
```

## 推荐：Cookie 头导入

新版 Chrome 对**日常默认用户目录**会忽略 `--remote-debugging-port`，桌面 Chrome 的 `9222` 常连不上。请用 DevTools 复制 Cookie：

```bash
python -m taskhub_browser import-cookie \
  --cookie "BI-token=...; rsid=...; ..." \
  --domain-filter ecbis.cn \
  --token-cookie BI-token \
  --require rsid \
  --out session.json
```

## CDP 导入（非默认配置）

仅当浏览器用**非默认** `--user-data-dir` 且带 `--remote-debugging-port=9222` 时：

```bash
python -m taskhub_browser import-browser \
  --cdp http://127.0.0.1:9222 \
  --domain-filter ecbis.cn \
  --out session.json
```

环境变量：`BROWSER_CDP`（或兼容 `BIANJIE_CHROME_CDP`）。

## 代码调用

```python
from taskhub_browser import import_from_cookie_header, import_from_cdp

path, payload = import_from_cookie_header(
    "BI-token=a; rsid=b",
    out="session.json",
    domain_filter="ecbis.cn",
    required_cookie_names=["rsid"],
)
```

通用 session 含 `cookies` / `token` / `meta`，**不含**业务 `api_base`。边界 BI 请用：

```bash
python -m bianjie session import-cookie --cookie "..."
```

## 网络监听（主路径：CDP 附着真实 Chrome）

**主用法**是 `connect_over_cdp` 附着**已有用户数据**的 Chrome（登录态/历史都在），  
不是 `launch` 一个空白、无历史的 Chromium。

注意：新版 Chrome 对**日常默认**用户目录常忽略 `--remote-debugging-port`。  
要监听「有历史」的配置，请用**非默认** `--user-data-dir` 启动并带调试端口，例如：

```text
chrome.exe --remote-debugging-port=9222 --user-data-dir="D:\chrome-debug-profile"
```

（可把日常配置复制/同步到该目录；详见上文 CDP 说明与 `format_cdp_setup_help`。）

```python
from taskhub_browser import NetworkListener, parse_query

# 附着真实 Chrome，按 url 子串选中已打开的 tab
lis = NetworkListener.connect_cdp(
    "http://127.0.0.1:9222",
    url_contains="example.com",
)

# 先挂 wait（内部 page.wait_for_event，同步 API 可泵 CDP），再触发流量：
# - 同线程：page.click / goto；或
# - 你在已附着的真实 Chrome 里手动点页面
resp = lis.wait_for_response(url_contains="/api/data", timeout_s=60.0)
print(resp.status, resp.url, parse_query(resp.url))

# 持续回调（与 wait 可并存）
lid = lis.on_response(lambda r: print(r.status, r.url), url_contains="/api/")
# ...
lis.off(lid)
lis.close()  # 只断开 CDP / 停 Playwright，不杀用户 Chrome
```

`connect_cdp` 路径下 `close()` 会调用 Playwright `browser.close()`，语义与 `cdp.py` 相同：仅**断开 CDP 附着**，**不会结束**你手动启动的 Chrome 进程，随后 `pw.stop()`。

也可对已有 Playwright `page` 构造：`NetworkListener(page)`（不持有 browser 生命周期，`close()` 只做 `stop()`，不关 CDP）。

监听只提供通用 URL/headers/body 快照，**不解析任何业务签名字段**。

## 模块

| 文件 | 作用 |
|------|------|
| `cookies.py` | 解析 Cookie 头、按域名过滤 |
| `cdp.py` | CDP 拉 Cookie、默认目录限制说明 |
| `session.py` | 组装/读写通用 session |
| `listen.py` | Playwright 网络监听、CDP 选页 |
| `__main__.py` | CLI |
