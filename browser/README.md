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
python -m browser import-cookie \
  --cookie "BI-token=...; rsid=...; ..." \
  --domain-filter ecbis.cn \
  --token-cookie BI-token \
  --require rsid \
  --out session.json
```

## CDP 导入（非默认配置）

仅当浏览器用**非默认** `--user-data-dir` 且带 `--remote-debugging-port=9222` 时：

```bash
python -m browser import-browser \
  --cdp http://127.0.0.1:9222 \
  --domain-filter ecbis.cn \
  --out session.json
```

环境变量：`BROWSER_CDP`（或兼容 `BIANJIE_CHROME_CDP`）。

## 代码调用

```python
from browser import import_from_cookie_header, import_from_cdp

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

## 模块

| 文件 | 作用 |
|------|------|
| `cookies.py` | 解析 Cookie 头、按域名过滤 |
| `cdp.py` | CDP 拉 Cookie、默认目录限制说明 |
| `session.py` | 组装/读写通用 session |
| `__main__.py` | CLI |
