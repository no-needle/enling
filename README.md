# spider/p1 — 多业务库 + 公共能力 + 任务入口

| 层 | 包 | 文档 |
|----|------|------|
| 业务库 | [`bianjie/`](bianjie/)、[`doudian/`](doudian/)、[`kwaixiaodian/`](kwaixiaodian/)、[`tmall/`](tmall/) | 各包 [`docs/`](doudian/docs/) |
| 任务 | [`apps/`](apps/) | [apps/README.md](apps/README.md) |
| 公共 | [`common/`](common/)（feishu / browser / db / jfbym / taskhub） | [common/README.md](common/README.md) |

约定见 [`AGENTS.md`](AGENTS.md)。风控见 [`docs/风控说明.md`](docs/风控说明.md)。

## 仓库结构

```text
bianjie/ doudian/ kwaixiaodian/ tmall/   # 业务库
apps/                                    # 可调度任务入口
common/                                  # 公共能力
  feishu/ browser/ db/ taskhub/
scheduler/                               # 设备 Worker（拉任务执行）
taskhub_server/                          # 双队列网关 + 管理 API
web/taskhub-admin/                       # 调度管理前端（Vue3）
tests/ docs/
.env.example
```

## 安装

```bash
python -m pip install -r requirements.txt
copy .env.example .env
copy bianjie\.env.example bianjie\.env
copy doudian\.env.example doudian\.env
```

- **根 `.env`**：只放公共（`FEISHU_*` / `MYSQL_*` / `JFBYM_*` / `TASKHUB_*` / `DEVICE_ID`）
- **业务 `.env`**：如 `bianjie/.env`、`doudian/.env`（见各包 `.env.example`）
- 加载：`common.envload.load_envs("doudian")`（先根后包）

## 批次更新并重启（可选）

管理端「设备管理 → 更新并重启」会：暂停领单 → 各机 `git` 快进拉代码 → 触发本机 Windows 计划任务重启服务 → 核验版本后再恢复领单。完整说明见 [`docs/TaskHub批次更新.md`](docs/TaskHub批次更新.md)。

环境变量写在**各机**根 `.env`（或服务进程环境），示例见 [`.env.example`](.env.example)：

| 变量 | 谁配 | 作用 |
|------|------|------|
| `TASKHUB_UPDATE_BRANCH` | Server / 各 Worker（可选） | 允许拉取的远端分支，**默认 `main`** |
| `TASKHUB_UPDATE_RESTART_TASK` | Server / 各 Worker **各自** | Windows「任务计划程序」任务名；网页同名字段须一致 |
| `TASKHUB_UPDATE_WORKER_KEYS` | **仅 Server** | `{"设备ID":"密钥"}` JSON，密钥 ≥24 字符 |
| `TASKHUB_UPDATE_WORKER_KEY` | **每台 Worker** | 该设备自己的密钥，须出现在 Server 的 `WORKER_KEYS` 里 |

网页「代码目录」默认示例为 `D:\waai_automation`；「重启计划任务」举例：`TaskHub Server Restart` / `TaskHub Worker Restart`（须先在本机建好同名计划任务）。

## 三个服务怎么跑

本机联调调度链路需要开 **3 个进程**（网关 → 管理页 → Worker）。细节见 [`taskhub_server/README.md`](taskhub_server/README.md)。

根 `.env` 最少配置示例：

```env
TASKHUB_BASE_URL=http://127.0.0.1:8088
TASKHUB_TOKEN=local-dev-hb
DEVICE_ID=waai004
# 可选：TASKHUB_JWT_SECRET=请改成足够长的密钥
# 首次空库管理员默认 admin / admin123（TASKHUB_ADMIN_USER / TASKHUB_ADMIN_PASSWORD）
```

### 1）任务网关 `taskhub_server`

```bash
python -m taskhub_server --host 0.0.0.0 --port 8088
# 健康检查：http://127.0.0.1:8088/health
```

- 提供 `/dispatch/*`、`/tasks/*`、管理 API、JWT 登录、任务状态 WebSocket
- Worker 与管理端都连这里；`TASKHUB_TOKEN` 非空时管理接口需登录或带网关 Token

### 2）管理前端 `web/taskhub-admin`

```bash
cd web/taskhub-admin
npm install
npm run dev
# 浏览器打开 http://127.0.0.1:5173 （Vite 已代理 /api → 8088）
```

- 登录后可管应用 / 设备 / 店铺 / 任务 / 用户与角色权限
- 账号由管理员在「用户管理」添加（无自助注册）；首次可用默认管理员登录
- 在总览页填写渠道、店铺并点击「取任务」，将该店铺排队中的渠道商品批量加入任务队列。

### 3）设备 Worker `scheduler`

```bash
# 与网关同一台机时，TASKHUB_BASE_URL 指向 127.0.0.1:8088，DEVICE_ID 与管理页设备一致
python -m scheduler
# 试跑一条后退出：python -m scheduler --max-tasks 1 --once-empty-exit
```

- 默认按 `DEVICE_ID` 拉取 `/dispatch/next` → `apps.run_job` → ack，并上报设备/RPA 心跳
- Worker 只从任务队列领单。渠道商品转入后，在「任务管理」中查看执行状态。
- 在任务操作菜单打开「执行记录」，可按批次查看运行日志。日志保留 72 小时。上手说明和当日功能见 [2026-12-04 开发更新](docs/2026-12-04-开发更新.md)。
- 需先在管理页登记应用、创建任务，且任务指定设备或允许任意设备领取

建议启动顺序：先 **1 网关**，再 **2 前端**，最后 **3 Worker**。

## 快速入口

```bash
python -m bianjie login
python -m doudian session show
python -m apps.doudian_publish --record-id recXXX
python -m apps apps/jobs/doudian_publish.example.json
python -m common.feishu list-records --app-token <app_token> --table-id <table_id> --max-pages 1
python -m common.browser import-cookie --cookie "..."
python -m pytest -v
```

## 依赖总览

| 库 | 用途 |
|----|------|
| `requests` | HTTP；Session / 飞书 |
| `cryptography` | 边界 BI 加解密 |
| `python-dotenv` | 加载 `.env` |
| `playwright` | Chrome CDP |
| `pymysql` | `common.db` |
| `fastapi` / `uvicorn` / `PyJWT` | `taskhub_server` 网关 + 管理端登录 |
| `pytest` / `responses` | 单测 |
