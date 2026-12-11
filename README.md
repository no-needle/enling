# spider/p1 — 多业务库 + 公共能力 + 任务入口

从一条上架任务了解项目结构、各模块用法和技术栈，参见 [多平台自动化项目模块功能与使用手册](docs/模块功能与使用手册.md)。

开发新任务时，可以从 [爬虫与 RPA 脚本开发配置指南](docs/爬虫与RPA脚本开发配置指南.md) 跑通本机练习，再用 [公共模块使用手册](docs/公共模块使用手册.md) 查已有接口。

容器启动、外置 Windows Worker、MySQL 和 Redis 数据服务及生产存储迁移，参见 [TaskHub Docker 部署与生产数据方案](docs/TaskHub-Docker部署.md)。

异地 Windows Worker 加入虚拟内网、配置 SSH 公钥及验证中枢连接，参见 [虚拟内网与 Windows SSH 接入手册](docs/虚拟内网与Windows-SSH接入.md)。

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

## TaskHub Server、Worker 与 MeshCentral 部署手册

适用环境为 Windows。示例 Server 为 10.1.0.4，Worker 为 10.1.0.25。替换文中的主机、目录和占位凭据。每套环境部署一套 TaskHub Server 和 MeshCentral，每台执行机器各运行一个 Worker 和 Mesh Agent。MeshCentral、Agent、数据库、证书与凭据在本机安装或保存。

### 1. 网络和运行环境

| 组件 | 测试端口与可达范围 |
| --- | --- |
| TaskHub Server | 18088，Worker 和前端代理可达 |
| TaskHub 管理前端 | 5197，操作员浏览器可达 |
| MeshCentral | 18443，操作员浏览器和 Worker 的 Agent 都须可达 |
| Chrome CDP | 9222，仅 Worker 本机访问 |

Server 安装 Git、Python 和 Node.js。Worker 安装 Git、Python 和业务需要的 Chrome。正式环境使用 HTTPS，反代需要支持 TaskHub /api/ws 和 MeshCentral 的 WebSocket。Agent 主动连接 MeshCentral，Worker 侧无需向操作员开放远程桌面端口。

### 2. 部署 Server 和前端

在 Server 仓库根运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
New-Item -ItemType Directory -Force D:\TaskHubData | Out-Null
```

将以下配置放入 Server 服务启动脚本的进程环境：

```powershell
$env:TASKHUB_TOKEN = '<与 Worker 一致的网关口令>'
$env:TASKHUB_JWT_SECRET = '<独立的随机签名密钥>'
$env:TASKHUB_ADMIN_USER = 'admin'
$env:TASKHUB_ADMIN_PASSWORD = '<首次部署的管理员密码>'
$env:TASKHUB_DB_PATH = 'D:\TaskHubData\hub.db'
$env:TASKHUB_SEED = '0'
$env:TASKHUB_LEASE_SECONDS = '600'
$env:TASKHUB_MAX_RUN_SECONDS = '7200'
$env:TASKHUB_HEARTBEAT_TIMEOUT_SEC = '90'
.\.venv\Scripts\python.exe -m taskhub_server --host 0.0.0.0 --port 18088
```

| 配置 | 说明 |
| --- | --- |
| TASKHUB_ADMIN_USER / TASKHUB_ADMIN_PASSWORD | 初始化空库时生效，已有账号从后台维护 |
| TASKHUB_JWT_SECRET | 重启时保留原值，避免原有登录会话失效 |
| TASKHUB_DB_PATH | 生产和测试分库，重启、升级后使用原数据库 |
| TASKHUB_SEED | 0 关闭示例任务 |
| TASKHUB_LEASE_SECONDS / TASKHUB_MAX_RUN_SECONDS | 租约秒数、单轮执行总上限 |
| TASKHUB_LEGACY_BASE_URL / TASKHUB_LEGACY_TOKEN | 使用旧渠道队列时在 Server 配置 |

先请求 http://127.0.0.1:18088/health，核对启动日志里的数据库路径和队列数量。登录后启用所需应用，配置店铺、登录账号及允许使用的设备。

```powershell
Set-Location D:\spider\p1\web\taskhub-admin
npm ci
npm run build
```

正式环境托管 dist，让 /api/ 同源转发至 Server，其中 /api/ws 开启 WebSocket 升级。浏览器页面路由回退到 index.html，API 路由优先匹配代理。测试可用 npm run dev。仓库 Vite 默认代理 8088，本示例用 18088 时需要同步修改测试代理目标，否则登录会报 HTTP 500。

### 3. 部署 Worker

每台 Worker 检出部署分支，按 Server 的方式安装 Python 依赖。在 **Worker 仓库根 .env** 或 Worker 服务进程环境写入：

```dotenv
DEVICE_ID=waai031
TASKHUB_BASE_URL=https://<TaskHub服务地址>
TASKHUB_TOKEN=<与Server一致的网关口令>
SCHEDULER_HEARTBEAT_SECONDS=30
CHROME_CDP=http://127.0.0.1:9222
```

内网联调可用 TASKHUB_BASE_URL=http://10.1.0.4:18088。每台 Worker 使用唯一设备 ID。飞书、MySQL、短信等共用凭据按根 .env.example 配置，平台专用项按对应业务包的示例配置。真实配置留在设备本机。抖店和天猫使用同一个自动化 Chrome profile；首次运行要验证服务账号能启动 Chrome 并登录。

```powershell
Set-Location D:\waai_automation
.\.venv\Scripts\python.exe -m scheduler
```

日志显示「心跳已上报」后，在设备管理确认设备在线，再创建一条绑定设备的测试任务验证领取和回报。需要浏览器界面的 Worker 在实际操作桌面的 Windows 用户会话里托管。

### 4. 部署 MeshCentral

先在受控的测试网络部署。联调版本是 MeshCentral 1.3.2。创建独立安装目录和持久化数据目录：

```powershell
New-Item -ItemType Directory -Force D:\MeshCentral\meshcentral-data | Out-Null
Set-Location D:\MeshCentral
npm install meshcentral@1.3.2
node .\node_modules\meshcentral\meshcentral.js --datapath D:\MeshCentral\meshcentral-data
```

首次只在受控环境初始化管理员，之后关闭开放注册。在 meshcentral-data/config.json 配置，例如：

```json
{
  "settings": {
    "cert": "10.1.0.4",
    "port": 18443,
    "redirPort": 0,
    "mpsPort": 0,
    "wanOnly": true,
    "allowedFramingOrigins": ["http://127.0.0.1:5197"],
    "sessionSameSite": "none"
  },
  "domains": {
    "": {
      "title": "TaskHub Remote",
      "newAccounts": false,
      "webPublicPath": "D:/MeshCentral/taskhub-public"
    }
  }
}
```

- allowedFramingOrigins 填浏览器实际打开的 TaskHub 完整来源，包括协议与端口。localhost 和 127.0.0.1 属于不同来源。正式环境用实际 HTTPS 来源。
- 正式环境配置浏览器信任并匹配地址的证书。测试 CA 必须先核验证书来源，再由测试账号信任。Node 的 CA 配置与 Edge 的信任库分别处理。
- MeshCentral 若提示 Windows 依赖缺失，按它输出的版本在自己的目录补装。Agent 文件下载失败时检查 GitHub 下载与代理连通性。
- 在 MeshCentral 创建设备组，以及有目标组桌面分享权限的专用账号。保留桌面连接通知。

#### 安装并绑定 Mesh Agent

1. 在 MeshCentral 设备组下载 Windows 对应架构的安装包。已有 Agent 的机器先核对它属于哪个管理系统。
2. 将生成的包复制到 Worker，用有安装权限的账号执行安装。

```powershell
Start-Process -FilePath 'D:\Installers\meshagent64-TaskHub.exe' -ArgumentList '-fullinstall' -Wait
Get-Service -Name 'Mesh Agent'
```

3. 在 MeshCentral 中核对在线节点的主机和 IP，复制节点 ID。进入 TaskHub「设备管理 → 编辑」，把该 ID 填到「远程节点」。TaskHub 心跳与 Mesh Agent 在线是两项独立检查。

### 5. 启用 TaskHub 内嵌远程桌面

给 **TaskHub Server 进程**配置：

```powershell
$env:TASKHUB_MESH_URL = 'https://10.1.0.4:18443'
$env:TASKHUB_MESHCTRL_PATH = 'D:\MeshCentral\node_modules\meshcentral\meshctrl.js'
$env:MESHCTRL_LOGINUSER = '<有设备分享权限的专用账号>'
$env:MESHCTRL_LOGINPASS = '<专用账号密码>'
# 测试实例使用自签证书时，指定已核验的 CA。
$env:NODE_EXTRA_CA_CERTS = 'D:\MeshCentral\meshcentral-data\root-cert-public.crt'
```

也可按所部署版本的 MeshCentral CLI 支持配置 MESHCTRL_TOKEN。凭据只配置在 Server，避免出现在浏览器和日志中。

将仓库里的 taskhub_server/meshcentral/taskhub-desktop.js 放到 MeshCentral 域的 webPublicPath/scripts/custom.js；已有自定义脚本时合并内容。重启相关服务后，用拥有设备读取和管理权限的 TaskHub 账号验证：

- 点「远程连接」，在设备页内自动连接桌面，验证键鼠和全屏。
- 切换「卡片」，确认已绑定设备能取得快照，每 30 秒发起新一轮；点击快照可进入操作会话。
- Edge 提示页面不可用时，先直接访问 MeshCentral 根地址确认测试证书，再核对 TaskHub 来源白名单。重新连接会签发新的短时会话。

### 6. 常驻、守护和批次更新

长期运行交给 Windows 服务管理器或计划任务托管。需要 Chrome 界面的 Worker 要运行在目标用户的交互会话。启动脚本固定仓库目录、解释器路径和进程环境。

- **Server 守护**：每分钟检查 TaskHub 健康接口。TaskHub 在线而 MeshCentral 未监听时，按原数据目录和端口启动 MeshCentral。
- **Worker 守护**：确认对应 Scheduler 进程运行后，如果 Mesh Agent 服务停止就启动。Server 和 Worker 启动时也可以各触发一次守护检查。
- **无窗口运行**：计划任务可通过 wscript.exe 包装 PowerShell，用 WScript.Shell.Run(command, 0, True) 隐藏控制台。守护与重启任务各自调用固定脚本。

批次更新的计划任务和 SSH 预检详见 [TaskHub 批次更新](docs/TaskHub批次更新.md)。启用时填写：

| 变量 | Server | Worker |
| --- | --- | --- |
| TASKHUB_UPDATE_BRANCH | 目标远端分支，默认 main | 相同分支 |
| TASKHUB_UPDATE_RESTART_TASK | Server 重启计划任务名称 | 本机 Worker 重启计划任务名称 |
| TASKHUB_UPDATE_WORKER_KEYS | 设备 ID 到独立密钥的 JSON，每个密钥至少 24 字符 | 留空 |
| TASKHUB_UPDATE_WORKER_KEY | 留空 | Server 为该设备配置的密钥 |

以服务运行账号验证 origin 的 SSH 免密访问。后台路径填实际启动目录，重启任务名称与环境变量一致。联调要覆盖全局排空、Worker 先重启、Server 后重启、断线自动恢复和最终版本核验。

### 7. 验收速查

| 症状 | 检查 |
| --- | --- |
| 登录报 500 | 前端代理目标、Server /health |
| 设备不在线 | Worker 网关地址、令牌、设备 ID 与心跳 |
| 任务一直排队 | 账号登录设备限制、任务绑定、维护暂停状态 |
| 未签发桌面会话 | MeshCentral 监听、CLI 路径、TLS 信任、设备绑定和服务账号权限 |
| 浏览器不能内嵌 | 测试 CA 信任、allowedFramingOrigins、访问入口是否一致 |
| 更新停在预检 | SSH 主机密钥和私钥、目标分支、是否能快进、计划任务权限 |
| 守护没有恢复 | 当前主服务是否运行、计划任务最近退出码与本机日志 |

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
