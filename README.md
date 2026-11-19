# spider/p1 — 边界 BI + 飞书公共能力

本仓库同时承载：

| 包 | 职责 | 文档 |
|----|------|------|
| [`bianjie/`](bianjie/) | 边界 BI（`waai.ecbis.cn`）登录、Session、词根/市场接口、单条验证 | [bianjie/README.md](bianjie/README.md) |
| [`feishu/`](feishu/) | 飞书企业自建应用鉴权 + 多维表 CRUD（多项目可复用） | [feishu/README.md](feishu/README.md) |
| [`browser/`](browser/) | 浏览器公共能力（Cookie/CDP→session；后续可扩展） | [browser/README.md](browser/README.md) |

约定与编码规范见 [`AGENTS.md`](AGENTS.md)。风控码与客户端规避见 [`docs/风控说明.md`](docs/风控说明.md)。

## 仓库结构

```text
bianjie/                 # 边界 BI 业务包
feishu/                  # 飞书多维表公共包
browser/                 # 浏览器公共包（Cookie/CDP 等）
tests/                   # 单测（pytest + responses）
docs/                    # 风控说明、设计/计划稿
.env.example             # 凭据模板（复制为 .env，勿提交真实密钥）
.bianjie_session.json    # 登录 Cookie（本地，gitignore）
.bianjie_devices.json    # deviceId 设备库（本地，gitignore）
```

## 安装

```bash
python -m pip install -r requirements.txt
copy .env.example .env
```

在 `.env` 中按业务填写：

- **边界 BI**：`BIANJIE_USERNAME` / `BIANJIE_PASSWORD` 等（详见 [bianjie/README.md](bianjie/README.md)）
- **飞书**：`FEISHU_APP_ID` / `FEISHU_APP_SECRET`（详见 [feishu/README.md](feishu/README.md)）

禁止把真实账号、密码、完整 token、`deviceId` 提交进仓库；日志中的 token 需脱敏。

## 快速入口

```bash
# 边界 BI：登录并保存 Session
python -m bianjie login

# 飞书：多维表自检（需已配 FEISHU_*）
python -m feishu list-records --app-token <app_token> --table-id <table_id> --max-pages 1

# 单测
python -m pytest -v
```

具体子命令、代码示例、知识点说明以各包 README 为准。

## 浏览器反调试（仅抓包时）

在浏览器打开 `waai.ecbis.cn` 并开 DevTools 时，站点可能定时插入 `debugger`。优先 URL 加 `?debug=off`（或 `false` / `0`）后刷新再开 F12。  
**Python 调 API 不受影响**；Agent 若用浏览器自动化打开该站，默认带 `debug=off`。细节见 [`AGENTS.md`](AGENTS.md) 与 [bianjie/README.md](bianjie/README.md)。

## 依赖总览

| 库 | 用途 |
|----|------|
| `requests` | HTTP；`Session` 管 Cookie / 飞书请求 |
| `cryptography` | 边界 BI：AES 密码、RSA `access-referer` |
| `python-dotenv` | 加载 `.env` |
| `pytest` / `responses` | 单测与 HTTP mock |
| `playwright` | 可选，仅 bianjie 采集 deviceId |

标准库用途见 [`AGENTS.md`](AGENTS.md) 表格。
