# 边界BI 登录客户端设计

日期：2026-11-19  
状态：待用户确认后进入实现计划

## 目标

在空仓库 `d:\spider\p1` 中落地一个可复用的 Python 客户端，用于：

1. 调用 `https://biprodapi.ecbis.cn/prod/auth/login` 完成登录
2. 自动保存并复用登录 Cookie（`BI-token`、`rsid` 等）
3. 为后续业务接口提供统一的 `get` / `post` 封装（每次请求刷新 `access-referer`）

成功标准：用 `.env` 中的账号信息执行 CLI 后，能拿到 `code === 0` 的登录响应，且后续带 Cookie 的请求可继续访问需登录接口。

## 非目标

- 不实现完整业务爬虫/页面自动化
- 不破解或替换站点 WASM 加密实现；优先复用前端回退的 AES 逻辑
- 不提交真实账号、密码、`deviceId`、token 到仓库

## 技术选型

- 语言：Python 3
- HTTP：`requests`
- 加密：`cryptography`（AES-ECB 密码、RSA PKCS1 生成 `access-referer`）
- 配置：`.env` + `python-dotenv`

## 目录结构

```text
d:\spider\p1\
  .env.example
  .env                 # 本地凭据，gitignore
  .gitignore
  requirements.txt
  README.md
  bianjie/
    __init__.py
    crypto.py
    client.py
    cli.py
  docs/superpowers/specs/
    2026-11-19-waai-login-client-design.md
```

## 模块职责

### `bianjie/crypto.py`

- `encrypt_password(plain: str) -> str`  
  AES-128-ECB + PKCS7，密钥 `xishuiwangluoMDF`，输出 Base64。对应前端 WASM 不可用时的回退实现。
- `build_access_referer(pathname: str = "/login") -> str`  
  明文形如 `BI-{pathname}-{ms}-{nonce}`，RSA 公钥加密后 Base64，再拼接 `XTTI{tabTraceId}`。

### `bianjie/client.py`

- `BianjieClient`：持有 `requests.Session`、域名与 API 基址
- `login(username, password, device_id)`：  
  POST form：`userName`、`password`（加密）、`deviceId`、`domain=waai.ecbis.cn`、`agreementStatus=true`  
  请求头含 `Origin`、`Referer`、`X-Requested-With`、`access-referer`、`Content-Type: application/x-www-form-urlencoded`
- `get(path, params=None)` / `post(path, data=None, json=None)`：  
  自动带 Cookie；每次请求重新生成 `access-referer`
- 登录失败（`code != 0` 或 HTTP 异常）抛出明确异常，不静默吞掉

### `bianjie/cli.py`

- `python -m bianjie.cli` 读取环境变量并执行一次登录自检
- 打印精简结果（成功/失败、`code`、`domain`、`trace`），不打印完整 token 明文到日志（可只打印前后缀）

## 配置

`.env` / `.env.example`：

```env
BIANJIE_USERNAME=
BIANJIE_PASSWORD=
BIANJIE_DEVICE_ID=
BIANJIE_DOMAIN=waai.ecbis.cn
BIANJIE_API_BASE=https://biprodapi.ecbis.cn/prod
```

`deviceId` 来自浏览器 `localStorage.__ignore_device_id` 或登录请求抓包值。

## 数据流

```text
.env
  -> cli 读取凭据
  -> crypto.encrypt_password + build_access_referer
  -> POST /auth/login
  -> Session 保存 Set-Cookie (BI-token, rsid, ...)
  -> 后续 get/post 复用 Session + 新 access-referer
```

## 错误处理

- 缺少必要环境变量：启动时失败并提示缺失项
- 登录 `code != 0`：抛出 `LoginError`，附带 `code` / `content` / `trace`
- 网络超时：默认 30s，透出 `requests` 异常

## 测试与验证

- 人工：配置 `.env` 后运行 `python -m bianjie.cli`，确认登录成功
- 可选：用固定明文验证 `encrypt_password` 输出与抓包 `password` 一致（一致则采用本地 AES；不一致时 CLI 支持直接提交抓包密文做兜底，作为后续增强，首版不做）

## 风险与约定

- 站点若强制 WASM 路径且密钥不同，本地 AES 可能与线上不一致；首版先按回退密钥实现，必要时再对齐 WASM
- `access-referer` 是否服务端强校验未知；客户端按前端逻辑始终生成
- 当前目录尚未初始化 git；设计文档落盘后，提交需用户明确要求再执行
