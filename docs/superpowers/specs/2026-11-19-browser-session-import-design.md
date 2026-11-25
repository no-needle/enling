# 浏览器 Cookie → Session 导入（测试用）设计

日期：2026-11-19  
状态：已实现（2026-11-19）  
动机：边界 BI 单点登录；脚本 `login` 会挤掉浏览器登录态。测试采集应复用浏览器已有 Cookie。

## 目标

1. 通过 **CDP 附着**正在使用的 Chrome，导出 `ecbis.cn` 相关 Cookie。
2. 写成现有 `.bianjie_session.json` 格式，供 `load_session` / `demand` / 测试脚本使用。
3. 测试流程**不再调用 `login`**，避免互踢（`-7`）。

成功标准：

- `python -m bianjie session import-browser` 在已登录的调试 Chrome 上写出 Session。
- 随后 `python -m bianjie get /auth/info` 返回 `code=0`。
- 同一 Chrome 窗口仍保持登录（未触发新的服务端 login）。

## 非目标

- 粘贴 Cookie 请求头导入（本期不做 B）
- 自动打开浏览器并登录
- 修改 SSO / 多端策略本身
- 改 `verify` / demand 默认逻辑

## 方案（已选）

**A：CDP 附着导出 Cookie**，复用 `device collect` 的 `BIANJIE_CHROME_CDP` 约定。

## 前置（日常桌面 Chrome，非临时配置）

Chrome 必须带着调试端口启动才能 CDP 附着；已打开且无端口的窗口无法热连接。

```bat
REM 退出所有 chrome.exe 后：
chrome.exe --remote-debugging-port=9222
REM 或显式日常目录：
chrome.exe --remote-debugging-port=9222 --user-data-dir="%LOCALAPPDATA%\Google\Chrome\User Data"
```

1. 在该窗口打开 `https://waai.ecbis.cn/?debug=off` 并登录  
2. `.env`：`BIANJIE_CHROME_CDP=http://127.0.0.1:9222`  
3. **不要**使用 `%TEMP%\chrome-bianjie-debug` 等空配置目录

## 模块

```text
bianjie/session_import.py   # CDP 读 Cookie、过滤、组装 payload、写文件
bianjie/cli.py              # session import-browser
tests/test_session_import.py
bianjie/docs/README.md
.env.example                # 旁注：导入后测试勿 login
```

| 单元 | 职责 |
|------|------|
| `fetch_browser_cookies(cdp_url)` | Playwright `connect_over_cdp`，收集 contexts 的 cookies |
| `filter_ecbis_cookies(cookies)` | domain 含 `ecbis.cn` |
| `cookies_to_session_payload(...)` | 对齐 `save_session`：`cookies` + `token`(BI-token) + domain/api_base/plugs_base |
| `import_browser_session(...)` | 编排：拉取 → 校验 → 写路径 |
| CLI | 读 CDP / session 路径，脱敏打印，退出码 0/1 |

## Cookie 规则

- 保留 domain 包含 `ecbis.cn` 的项（含 `.ecbis.cn`、`waai` / `biprodapi` / `biplugs` 子域）
- 落盘字段：`name` / `value` / `domain` / `path`（与现有 `save_session` 一致）
- `token`：取名为 `BI-token` 的 cookie value；日志只打前后缀
- 若过滤后为空，或缺少 `BI-token` 与 `rsid` 之一：失败并提示先在该 Chrome 登录

## CLI

```bash
python -m bianjie session import-browser
python -m bianjie session import-browser --cdp http://127.0.0.1:9222 --session .bianjie_session.json
```

| 参数 | 默认 |
|------|------|
| `--cdp` | `BIANJIE_CHROME_CDP`（必填，否则退出并提示启动命令） |
| `--session` | `BIANJIE_SESSION_FILE` 或 `.bianjie_session.json` |

成功：stderr/stdout 打印 cookie 数量 + token 脱敏 +「测试请勿再 login」。  
失败：短错误 → stderr，退出码 1。

## 推荐测试流程

```bash
# 1. 调试 Chrome 已登录 BI
# 2. 导入 Cookie（不 login）
python -m bianjie session import-browser
# 3. 调业务
python -m bianjie get /auth/info
python scripts/fetch_root_key_list.py
```

## 测试（单测）

`tests/test_session_import.py`（mock，不连真浏览器）：

- 过滤只留 ecbis.cn
- 组装 payload 含 BI-token → token 字段
- 缺关键 cookie 时抛错 / 返回明确错误

## 安全

- Session 文件已 gitignore；导入结果同等凭证，禁止提交
- CLI 禁止整段打印 JWT / Cookie value

## 实现顺序

1. 纯函数：过滤 + payload 组装 + 单测  
2. CDP 拉取（对齐 `device_collect` 的 connect_over_cdp）  
3. CLI + README + `.env.example` 旁注  
