# TaskHub 环境安装与部署

先选要做的事。Windows 命令都在 PowerShell 里执行，每次复制一个完整代码块。

- **已有生产机** → [启动或更新](#quick-start) · [查看实际配置](#当前-server-用的配置) · [接入整机内存](#host-memory)
- **新机器上线** → [部署 Server](#server) · [安装 Worker](#worker) · [检查是否能领单](#checks)
- **本地写代码** → [开发环境](#开发环境) · [隔离测试](#测试环境)
- **网页更新** → [更新 Server 或 Worker](#发起批次) · [定时更新](#server-定时更新) · [失败处理](#更新失败后能否领单)
- **按需查阅** → [SSH 和 Git](#ssh) · [生产配置细节](#2-准备生产配置) · [远程桌面](#可选-meshcentral) · [回滚](#失败后怎么处理) · [备份](#持久卷与恢复验收) · [迁移旧库](#7-从旧-sqlite-迁入-mysql)

**配置文件别放错。** 生产 Server 读 `D:\TaskHubConfig\compose.env`。开发 Server 和 Windows Worker 各自读本机仓库根目录的 `.env`。平台账号和业务配置按需写入对应平台目录的 `.env`。

<a id="quick-start"></a>
## 生产机快速操作

2026-12-16 已核对生产机 `10.1.0.43`。登录这台机器，打开 Docker Desktop，等它启动完成，再打开 **PowerShell**。以下命令都在生产机执行。

### 服务停了，原来的容器还在

只需一条命令。它沿用原来的代码和配置。

```powershell
docker start taskhub-redis-1 taskhub-meshcentral-1 taskhub-server-1 taskhub-web-1
```

### 想更新代码

最简单的办法是登录[管理后台](https://taskhub.waai.space/)，打开「设备管理 → 更新并重启 → 更新 Server」。宿主机更新代理在线时，系统会暂停领单，等当前任务做完，再更新后台和网页。Worker 单独选。

**手动更新**前先暂停新任务、确认没有任务在执行。以下命令不会自动等任务结束。整段复制到 PowerShell，每次都从第一行开始。

```powershell
& {
    Set-Location D:\waai_automation -ErrorAction Stop
    python scripts/git_pull.py
    if ($LASTEXITCODE -ne 0) { throw '拉取失败，停止部署' }
    $env:TASKHUB_BUILD_REVISION = git rev-parse HEAD
    if ($LASTEXITCODE -ne 0) { throw '无法读取代码版本，停止部署' }
    $stack = @('-p','taskhub','--env-file','D:\TaskHubConfig\compose.env','-f','deploy/docker/compose.yaml','-f','deploy/docker/compose.redis.yaml','-f','deploy/docker/compose.meshcentral.yaml')
    docker compose @stack up -d --build --no-deps --wait server web
}
```

以上命令只更新 Server 和网页，保留 Redis 和远程桌面。只修改 Server 配置时，跳过拉取，在仓库根目录执行以下命令。直接重启不会加载新配置。

```powershell
Set-Location D:\waai_automation
$stack = @('-p','taskhub','--env-file','D:\TaskHubConfig\compose.env','-f','deploy/docker/compose.yaml','-f','deploy/docker/compose.redis.yaml','-f','deploy/docker/compose.meshcentral.yaml')
docker compose @stack up -d --no-build --no-deps --force-recreate --wait server web
```

容器已删除时按[首次部署](#server)重建。若提示找不到 `docker`，当前生产机可先执行下方命令。

```powershell
$env:Path = "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin;$env:Path"
```

### 怎么知道启动成功

```powershell
Invoke-RestMethod http://127.0.0.1:18088/health
```

看到 `ok` 为 `True` 后，更新时再对照 `revision` 与 `git rev-parse HEAD`，应为同一串字符。打开[公网健康检查](https://taskhub.waai.space/health)确认外网也已生效。若构建报 Docker Hub 连接失败，先检查网络，保留原容器，不要执行 `docker compose down`。

<a id="host-memory"></a>
### Windows Docker Desktop 如何显示整机内存

在运行 Docker Desktop 的 Windows 电脑上设置一次，Worker 无需安装。先拉取含本功能的代码，再用平时登录这台电脑的账号在仓库根目录运行。

```powershell
powershell.exe -NoProfile -File .\deploy\docker\install_host_memory.ps1
```

脚本会先试采一次，再创建并启动计划任务 `TaskHub Host Memory`。它在该账号登录时自动启动，用 `pythonw.exe` 在后台运行，每 10 秒更新一次 `memory.json`。不需要开新端口，也不需要配置网关密钥。

在 `D:\TaskHubConfig\compose.env` 添加或更新下面这一行，然后按上方的「想更新代码」重建 Server 和 Web。只改配置时也需要重建 Server。挂载目录只能放内存采样文件，不能填存有密码的上级目录。

```dotenv
TASKHUB_HOST_MEMORY_DIR=D:/TaskHubConfig/host-memory
```

总览每 30 秒刷新一次。点击「Windows 整机」或「Server 容器」可分别查看近 24 小时记录。整机读数可对照 Windows 任务管理器。容器用量可对照 `docker stats --no-stream taskhub-server-1`。「Docker 共享」表示多个容器共用的环境容量。两边的占用有重叠，不能相加。

整机超过 60 秒没有新数据时，网页会提示上报超时，容器读数仍能查看。可先检查计划任务和文件修改时间，再核对上面的目录是否已挂载到 Server。升级前记录的是虚拟机内存，新曲线从接入后开始累计。

```powershell
Get-ScheduledTask -TaskName 'TaskHub Host Memory' | Select-Object State
Get-Item D:\TaskHubConfig\host-memory\memory.json | Select-Object LastWriteTime
docker exec taskhub-server-1 cat /run/taskhub-host/memory.json
```

直接在 Windows 或原生 Linux 上运行 Server 时，程序自行读取整机内存，无需安装计划任务。原生 Linux Docker 可直接读取宿主机内存和容器用量。

### 当前 Server 用的配置

生产 Docker 读取 **`D:\TaskHubConfig\compose.env`**。改仓库根目录的 `.env` 不会改变这套容器的配置。以下列出实际生效的设置，密码和密钥只留在生产机。

- **网页入口**用 `TASKHUB_HTTP_BIND=0.0.0.0` 和 `TASKHUB_HTTP_PORT=18088`。外网访问 [TaskHub](https://taskhub.waai.space/)。
- **登录和设备通信**用 `TASKHUB_ADMIN_USER=admin`、初始密码 `TASKHUB_ADMIN_PASSWORD`、登录签名密钥 `TASKHUB_JWT_SECRET` 和 Worker 通信令牌 `TASKHUB_TOKEN`。后三项已设置。改初始密码不会重置已有账号。
- **任务数据**用远程 MySQL，`TASKHUB_DB_BACKEND=mysql`，`TASKHUB_MYSQL_DATABASE=operation`，端口 `3306`，连接超时 `10` 秒。专用连接项为空时，地址、端口、用户名和密码从同一文件的 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PASSWORD` 读取。当前没有本机 MySQL 容器，无需配置本地 MySQL 的管理员密码。
- **实时通知**用本机 Redis 容器。`TASKHUB_REDIS_URL` 已配置，容器内主机名为 `redis`，`TASKHUB_REDIS_CHANNEL=taskhub:prod:events:v1`，`REDIS_CONFIG_PATH=D:\TaskHubConfig\redis.conf`。
- **渠道队列**从 `TASKHUB_LEGACY_BASE_URL=https://hub.waai.space` 读取。`TASKHUB_LEGACY_TOKEN` 已设置，只有它为空时才用 `GATEWAY_TOKEN`。
- **后台更新**跟踪 `TASKHUB_UPDATE_BRANCH=main`。`TASKHUB_UPDATE_DOCKER_KEY` 用于宿主机更新代理，`TASKHUB_UPDATE_WORKER_KEYS` 保存各设备的更新密钥。两项已设置。`TASKHUB_BUILD_REVISION` 每次构建时由命令自动填写。
- **远程桌面**使用 MeshCentral `1.3.2`，入口为 [mesh.waai.space](https://mesh.waai.space/)，宿主机端口 `18443`。数据保存在 `D:\TaskHubConfig\meshcentral-data`。`MESHCTRL_LOGINUSER` 和 `MESHCTRL_LOGINPASS` 已配置，用于后台创建远程会话。

<a id="server"></a>

## 首次部署生产 Server

**第一步，准备电脑和代码。** 安装 Git、Python 3.12 和 Docker Desktop，启动 Linux 容器。已有仓库直接跳到第二步。新机器先[配置 GitHub SSH](#github)，再执行一次。

```powershell
git clone --branch main git@github.com:no-needle/waai_automation.git D:\waai_automation
```

**第二步，准备配置。** 下面的命令只在文件不存在时复制模板，已有生产机保留原文件。

```powershell
Set-Location D:\waai_automation
$taskhubConfig = 'D:/TaskHubConfig/compose.env'
New-Item -ItemType Directory -Force -Path (Split-Path $taskhubConfig) | Out-Null
if (!(Test-Path -LiteralPath $taskhubConfig)) {
    Copy-Item 'deploy/docker/compose.env.example' $taskhubConfig
}
notepad.exe $taskhubConfig
```

在打开的文件中，按[生产配置说明](#2-准备生产配置)填写管理员初始密码、登录密钥、Worker 通信令牌、旧渠道令牌和数据库连接。新环境使用独立库，先[建库并授权](#初始化调度库)，不要让测试服务接管线上任务。再按[Redis 配置示例](#远程-mysqltaskhub-自管-redis)准备 `D:\TaskHubConfig\redis.conf`。

**第三步，启动。** 如果已有可用的 MeshCentral 配置和账号，下面一段可以启动全部服务。全新环境先按[远程桌面初始化](#可选-meshcentral)建账号并填好凭据。暂时不用远程桌面时，去掉最后一个 `-f deploy/docker/compose.meshcentral.yaml`。

```powershell
Set-Location D:\waai_automation
$env:TASKHUB_BUILD_REVISION = git rev-parse HEAD
docker compose -p taskhub --env-file D:\TaskHubConfig\compose.env -f deploy/docker/compose.yaml -f deploy/docker/compose.redis.yaml -f deploy/docker/compose.meshcentral.yaml up -d --build --wait
```

打开 [本机健康检查](http://127.0.0.1:18088/health)，看到 `ok` 为真后登录后台。需要外网访问时再[配置公网入口](#配置公网-nginx-与内网穿透)。需要网页一键更新时再[启动宿主机更新代理](#首次启用)。

<a id="worker"></a>

## 安装并启动 Windows Worker

安装 Git、Python 3.12 和 Chrome，按[首次部署第一步](#server)下载代码。Worker 主动连接 Server，正常领单不用安装 Docker 或开放 SSH。

```powershell
Set-Location D:\waai_automation
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path -LiteralPath '.env')) { Copy-Item '.env.example' '.env' }
notepad.exe .env
```

### 每台机器分别配置

在[根模板](../.env.example)复制出的 `.env` 中去掉所需变量前面的 `#`。替换以下三项，每个变量只保留一个有效值。

```dotenv
TASKHUB_BASE_URL=https://taskhub.waai.space
TASKHUB_TOKEN=<与生产Server一致的令牌>
DEVICE_ID=<本机唯一编号>
```

- **飞书准备与素材下载**填写 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`，授权目标表和附件。三平台共用准备流程，核对[抖店模板](../doudian/.env.example)里的 `DOUDIAN_FEISHU_*`。
- **商品上架与回写**填写业务库 `MYSQL_HOST`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_DATABASE`。按需复制 [抖店](../doudian/.env.example)、[天猫](../tmall/.env.example)、[拼多多](../pdd/.env.example) 模板到同目录 `.env`。在账号管理启用账号，检查登录设备限制。新机单独登录，不复制其他设备的会话。
- **浏览器和接码**默认 `CHROME_CDP=http://127.0.0.1:9222`，找不到 Chrome 时填 `CHROME_PATH`。按接码方式选配 `SMS_*`、`FNYUNHAO_*`、`JFBYM_TOKEN`。仅查飞书无需启动浏览器。
- **运维**需要桌面时[安装 Agent](#安装并绑定-mesh-agent)。自动更新需每台独立的 `TASKHUB_UPDATE_WORKER_KEY`，与 Server 的 `TASKHUB_UPDATE_WORKER_KEYS` 对应。本机配置发布分支、`TASKHUB_UPDATE_RESTART_TASK` 和[重启方式](#接入-windows-worker)。不要分发管理员密码和 JWT 密钥。

### 启动和常驻

在使用 Chrome 的 Windows 用户桌面打开 PowerShell。首次前台启动便于查看日志，关闭窗口会停止。

```powershell
Set-Location D:\waai_automation
curl.exe -fsS https://taskhub.waai.space/health
.\.venv\Scripts\python.exe -m scheduler
```

长期运行时在任务计划程序选择「用户登录时」「仅当用户登录时运行」，程序填 `D:\waai_automation\.venv\Scripts\python.exe`，参数填 `-m scheduler`，起始目录填 `D:\waai_automation`。设置失败后重启、已有实例时不启动新实例，取消运行时长限制。先停止手工实例。开机后需有用户登录，登录启动任务与更新重启任务分开。

<a id="checks"></a>

### 验收与排障

1. 设备管理确认编号和心跳。健康检查成功但心跳 403 时核对网关令牌和反向代理响应。
2. 分配一条隔离测试任务，检查领取、执行记录、日志和回报。飞书准备成功可能自动生成真实上架任务，先核对下游试跑参数。
3. 悬停「排队中」查看账号绑定、浏览器占用、并发和维护状态。设备在线只代表有心跳。预检失败且确定未发安装指令时可恢复领取，安装结果不明时需核实并重试。
4. 渠道队列 503 查 Server 的旧网关令牌和地址。桌面打不开查 Agent、节点 ID、证书和嵌入来源。

## 开发环境

安装 Git、Python 3.12 和带 npm 的 Node.js（可与 Docker 构建保持一致，使用 24）。调试浏览器任务再装 Chrome。以下 PowerShell 窗口都从仓库根目录开始。

### 首次准备

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad.exe .env
```

- **MySQL。** Server 从根 `.env` 读取 `MYSQL_HOST`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_DATABASE`，并支持 `MYSQL_PORT` 和连接超时。已有 MySQL 地址时原生开发启动默认选择 MySQL，也可以设 `TASKHUB_DB_BACKEND=mysql`。如需在同一实例使用独立调度库，将已创建的调度库名设为 `TASKHUB_MYSQL_DATABASE`，其余连接项可沿用。
- **Redis。** 用 `REDIS_URL` 复用旧队列的 Redis 服务，或沿用已有的 `REDIS_HOST`、`REDIS_PORT`、`REDIS_DB` 和认证配置。可用 `TASKHUB_REDIS_URL` 覆盖地址。开发和生产共用 Redis 时，每个部署使用不同的 `TASKHUB_REDIS_CHANNEL`。
- **队列行为。** TaskHub 的任务、租约和账号权限以 MySQL 为准，Redis 通知队列等待者回查，并触发管理端的实时刷新。Redis 地址未配或暂时断开时，通过 MySQL 回查仍可领单。
- **首次启动。** Server 在选定数据库内创建 TaskHub 表。MySQL 默认关闭示例任务。要保留旧 SQLite 的任务和用户，先使用迁移命令导入空调度库。 [环境变量模板](../.env.example) · [SQLite 数据迁移](#7-从旧-sqlite-迁入-mysql)

### 每天怎么启动

只想调试后台时开前两个窗口。首次安装网页依赖或锁文件变化后，在仓库根目录执行一次 `npm.cmd --prefix web/taskhub-admin ci`。

### 窗口一启动 Server

在根 `.env` 填好上述数据库配置，并设置 `TASKHUB_DB_BACKEND=mysql`、`TASKHUB_SEED=0`、`TASKHUB_REDIS_CHANNEL=taskhub:dev:events`。填写独立的 `TASKHUB_TOKEN`、`TASKHUB_JWT_SECRET`、`TASKHUB_ADMIN_PASSWORD`，可指定 `TASKHUB_ADMIN_USER`。未用的 `TASKHUB_MYSQL_*` 保持注释，空值可能覆盖通用配置。

下面通过 Uvicorn 的 `--env-file` 将根文件载入本次进程，让鉴权项也生效。已有终端变量优先。先确认没有残留测试或生产变量。

```powershell
.\.venv\Scripts\python.exe -m uvicorn taskhub_server.app.main:app --env-file .env --host 127.0.0.1 --port 8088
```

### 窗口二启动管理页面

```powershell
npm.cmd --prefix web/taskhub-admin run dev
```

打开终端显示的地址，通常是 http://127.0.0.1:5173 。网页会把接口请求转给本机 8088 端口。

### 窗口三启动本机 Worker

根 `.env` 填 `TASKHUB_BASE_URL=http://127.0.0.1:8088`、唯一开发 `DEVICE_ID` 和窗口一的 `TASKHUB_TOKEN`。再按[业务配置](#每台机器分别配置)补齐目标平台。确认任务来源安全后运行。

```powershell
.\.venv\Scripts\python.exe -m scheduler
```

## 测试环境

完成首次准备后，在根目录执行 `.\.venv\Scripts\python.exe -m pytest -q tests`。接口测试用临时 SQLite 和模拟 HTTP 验证队列、租约、任务上下游与字段转换，无需访问开发 MySQL 或 Redis。运行 `python -m pytest` 时，网关测试会显式传入临时数据库文件。

手动测试管理后台时，在单独的 PowerShell 窗口启动隔离网关。

```powershell
$env:TASKHUB_DB_BACKEND = 'sqlite'
$env:TASKHUB_DB_PATH = Join-Path (Get-Location).Path '.tmp/taskhub-test/hub.db'
$env:TASKHUB_ADMIN_PASSWORD = Read-Host '仅用于本地空测试库的密码'
$env:TASKHUB_SEED = '0'
$env:TASKHUB_TOKEN = 'local-test-only-example'
$env:TASKHUB_JWT_SECRET = 'local-test-only-signing-example'
.\.venv\Scripts\python.exe -m taskhub_server --host 127.0.0.1 --port 8088
```

启动测试 Worker 前，将 `TASKHUB_BASE_URL` 指向本机测试网关，填相同的测试令牌和唯一设备 ID。真实飞书查询、平台发码和上架提交仍取决于任务参数与业务账号。试跑时使用测试账号和隔离的飞书记录。 [RPA 开发配置与试跑](爬虫与RPA脚本开发配置指南.md)

## 在网页更新服务

### 发起批次

使用具有 `user:admin` 和 `role:admin` 权限的管理端账号登录，打开「设备管理 → 更新并重启」。选择 Worker 后，为每台设备填写 Scheduler 实际使用的仓库根目录。Docker 宿主机工作区须干净，Worker 本地无冲突的改动可保留。Git 快进会覆盖 Worker 本地文件时，更新停止并报告该设备。

选择「更新 Worker」时，可以选一台、多台或全选可用设备，随时追加其他设备。选中设备立即暂停领取新任务，各自等待本机全部并发任务结束后再预检，空闲的设备可以同时更新。每台设备根据自己的分支预检并安装，重启后由新进程回连确认。目标提交和运行版本供排查使用，版本不同不会触发失败。若 Server 正在维护，设备仍需等全局暂停解除才能领单。

选择「更新 Server」时，两个本地队列暂停新领取，等待运行中的任务结束。Docker 宿主机重建 Server 和 Web 后，新 Server 连接同一个专用 MySQL 调度库，核验运行版本后恢复领单。每个调度库运行一个活动 Server。Worker 的 MySQL 业务库独立运行，Redis Pub/Sub 在 Server 重连后继续转发任务事件。

### Server 定时更新

在设备管理的「更新并重启」窗口启用「Server 定时更新」，选择每天的北京时间并保存。Windows Server 还需填写本机仓库目录。Docker Server 使用宿主机代理现有的仓库与 Compose 配置。

Server 在所选时刻的一分钟内最多发起一次更新。已有 Server 维护或 Docker 代理未就绪时，当天错过的计划不会补跑。单独更新 Worker 不影响定时计划。定时批次沿用暂停领单、排空和重启后的镜像核验。发布分支已经是运行版本时，检查结束后恢复领单。关闭定时开关只影响后续触发。

### 接入 Windows Worker

1. 在 Worker 上用运行 Scheduler 的账号验收 Git SSH。`origin` 使用 SSH 地址，该账号的私钥和已核验的 `known_hosts` 保存在本机。检查配置的发布分支可免交互访问。
2. 在任务计划程序中检查本机启动脚本，按下文选择重启方式。运行 Scheduler 的账号要能查询对应任务，使用独立重启任务时还需有运行权限。需要操作 Chrome 时，在实际操作桌面的 Windows 用户会话中启动 Worker。
3. 在 Worker 根目录的 `.env` 设置本机发布分支 `TASKHUB_UPDATE_BRANCH`（默认 `main`）、重启方式和计划任务名。设置 `TASKHUB_UPDATE_WORKER_KEY` 为该设备专用的随机密钥，至少 24 字符。
4. 在 Server 的 Compose 环境文件中设置 `TASKHUB_UPDATE_WORKER_KEYS`，内容为设备 ID 到对应更新密钥的 JSON 对象。按总手册重新加载 Server 容器配置，再重启已运行的 Worker 以读取配置。Worker 以 `TASKHUB_BASE_URL=https://taskhub.waai.space` 访问更新接口，真实密钥只保存在部署机器。

**已有常驻脚本的机器**，先确认脚本会在 `python -m scheduler` 正常退出后自动重新启动它。若计划任务始终处于运行中，重复启动又会被 Windows 忽略，可按以下示例填写。任务名换成本机实际的常驻任务名。

```dotenv
TASKHUB_UPDATE_RESTART_MODE=supervisor
TASKHUB_UPDATE_RESTART_TASK=WAAI Scheduler
```

**已有独立重启任务的机器**，使用默认方式。计划任务需要实际停止旧进程并拉起新进程。只有手动启动窗口的机器要先配置重启任务，直接使用 `supervisor` 会导致进程退出后一直离线。

```dotenv
TASKHUB_UPDATE_RESTART_MODE=task
TASKHUB_UPDATE_RESTART_TASK=\TaskHub\RestartWorker
```

首次切换先更新 Server 和 Web，再让旧 Scheduler 在空闲时加载新版代码并重启一次，之后即可从网页更新。可在 Worker 代码目录中用实际运行账号检查分支和计划任务，将示例分支与任务名替换为本机配置。

```powershell
git -c 'core.sshCommand=ssh -o BatchMode=yes -o ConnectTimeout=10' ls-remote --exit-code origin refs/heads/main
schtasks.exe /Query /TN '\TaskHub\RestartWorker'
```

用空闲测试机在网页发起一次更新，确认旧进程退出、新进程回连。常驻脚本已经在运行时，重复启动计划任务可能被 Windows 忽略，不能用它判断重启是否成功。新版本需要安装依赖时，把相应步骤放到本机受控脚本中。

### 原生 Windows Server 兼容

已有原生 Windows Server 可沿用本地更新方式。为 Server 进程配置它自己的 `TASKHUB_UPDATE_RESTART_TASK`、SSH `origin`、发布分支和 Worker 密钥表，弹窗里只填 Server 仓库根目录。Server 重启后应连接原调度库。原生开发默认读取根 `.env` 的 `MYSQL_*`，可用 `REDIS_URL` 复用旧队列的 Redis。仍在使用已有 SQLite 文件的实例应保留显式的 `TASKHUB_DB_BACKEND=sqlite` 和原 `TASKHUB_DB_PATH`。切换到 MySQL 时需要显式迁移旧库。原生部署如有前端构建或依赖安装，由本机受控重启脚本处理。

### 更新失败后能否领单

- **等待或检查中**可在设备行取消。预检失败且确认未下发安装时，设备自动恢复领单。等待业务任务执行结束的时间不计入更新超时。
- **安装或重启中**等待设备回报，空闲后等待上线和开始预检后的更新各有 10 分钟超时。收到安装指令后失败的设备暂停领单。检查计划任务和进程状态，点击「重试」会重新读取本机分支。确认设备可安全领单后也可点「结束更新」解除暂停。此操作无法撤回已发指令或回滚代码。
- **旧版提示运行版本与目标不一致**时，已经重启的 Worker 再次连接后会自动消除该误报。其他故障需要单独处理。某台机器失败不影响继续选择其他设备。
- Server 排空时，有效租约继续等待。出现失效租约会中止本轮更新并恢复领单，相关任务标为失败。先核对设备、任务 ID、平台商品和飞书，再决定是否重跑。

<a id="ssh"></a>

## 附录 · 基础软件与 SSH

- **负责远程管理的电脑**日常使用浏览器。需要 SSH 时安装 OpenSSH Client，加入虚拟内网。
- **每台 Windows Worker**安装 Git、Python 3.12 和 Chrome。访问内网数据库时接入对应网络。需要远程命令行管理的机器另装 OpenSSH Server。
- **生产 Server 宿主机**准备 Git、Docker 引擎和 Compose v2。启用宿主机更新代理时另装 Python 和 SSH 客户端。使用受支持的 Windows 桌面宿主机时，可按官方说明安装 Docker Desktop 并启动 Linux 容器引擎。MySQL 和 Redis 按现有生产拓扑配置。 [Docker Windows 安装](https://docs.docker.com/desktop/setup/install/windows-install/)

在对应机器上检查所需命令。Docker 命令只需要在宿主机执行。

```powershell
git --version
ssh -V
py -3.12 --version
docker version
docker compose version
```

如果发起端没有 `ssh.exe`，用管理员 PowerShell 安装客户端。

```powershell
Add-WindowsCapability -Online -Name 'OpenSSH.Client~~~~0.0.1.0'
```

## 从本机免密连接远程设备

### 在发起连接的电脑生成并取得公钥

用实际发起连接的 Windows 账号打开 PowerShell。先运行下面的命令检查文件，再根据结果选择对应的步骤。已有密钥使用其他文件名时，把 `taskhub_worker_ed25519` 改成实际的私钥文件名。

```powershell
$sshDir = Join-Path $env:USERPROFILE '.ssh'
New-Item -ItemType Directory -Force -Path $sshDir | Out-Null
$workerKey = Join-Path $sshDir 'taskhub_worker_ed25519'
$workerPublicKey = "$workerKey.pub"
"私钥存在：$(Test-Path -LiteralPath $workerKey -PathType Leaf)"
"公钥存在：$(Test-Path -LiteralPath $workerPublicKey -PathType Leaf)"
```

**私钥和公钥都在。** 继续用现有密钥。把下面整段复制到提示符以 `PS` 开头的 PowerShell 窗口。若当前是 CMD（例如 `C:\Users\Mayn>`），先输入 `powershell.exe`。变量只在当前窗口有效。下面这组命令也适用于补回公钥或生成新密钥之后。

```powershell
Get-ChildItem "$env:USERPROFILE\.ssh\*.pub" | ForEach-Object {
    $_.Name
    Get-Content -LiteralPath $_.FullName
}
```

从终端复制用于连接 Worker 的公钥完整一行。如果目录里没有公钥文件，按下文恢复或生成。

**只剩私钥，或公钥文件是空的。** 先列出文件名，确认用于连接 Worker 的原私钥叫什么。下方用 `id_ed25519` 举例，按实际文件名替换，路径末尾填写私钥文件名。

```powershell
Get-ChildItem "$env:USERPROFILE\.ssh" -File | Select-Object Name, Length
ssh-keygen.exe -y -f "$env:USERPROFILE\.ssh\id_ed25519"
```

成功后直接从终端复制以 `ssh-ed25519` 或 `ssh-rsa` 等开头的完整公钥行。该命令只输出公钥，原私钥和 `.pub` 文件均保持原样。使用原私钥导出的公钥指纹不变，Worker 已有的授权继续有效。若没有输出公钥，按终端显示的原始错误核对文件名、文件格式或私钥口令。

**私钥和公钥都没有。** 生成一对新密钥，按提示设置私钥口令。

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.ssh" | Out-Null
ssh-keygen.exe -t ed25519 -C 'taskhub-worker-control' -f "$env:USERPROFILE\.ssh\taskhub_worker_ed25519"
```

生成成功后，用下面这条命令把公钥直接输出到终端。若生成时用了其他文件名，替换命令中对应的 `.pub` 文件名。

```powershell
Get-Content "$env:USERPROFILE\.ssh\taskhub_worker_ed25519.pub"
```

**只剩公钥。** 先找回配对私钥。公钥无法还原私钥。找不回时，用新文件名生成密钥对，并把新公钥追加到每台 Worker 的授权文件，例如先将文件名改为 `taskhub_worker_ed25519_v2`，再执行生成命令。

看到覆盖提示时先选 `n`。覆盖旧私钥会使本机无法再凭原公钥登录只登记了旧授权的 Worker。用新文件名生成密钥对可以继续保留旧连接。换钥时先追加新公钥，逐台确认新密钥能登录，最后按需撤销旧授权。

复制终端中以 `ssh-ed25519` 开头的完整一行。接下来在**每台被连接的 Worker** 上执行下节的公钥授权命令。私钥留在发起连接的电脑。若私钥带口令，可在发起端用管理员 PowerShell 启用 `ssh-agent`，再由实际发起连接的账号加载私钥。

```powershell
# 管理员执行
Set-Service ssh-agent -StartupType Automatic
Start-Service ssh-agent
# 实际发起连接的账号执行
ssh-add.exe "$env:USERPROFILE\.ssh\taskhub_worker_ed25519"
```

### 在被连接的 Windows 设备安装并授权

由目标机管理员按[安装服务、限制来源、追加公钥与验收](虚拟内网与Windows-SSH接入.md#3-在-windows-worker-安装-openssh-server)操作。保留已有授权。核对主机指纹后，从管理端用实际账号和私钥验收。

```powershell
ssh.exe -o BatchMode=yes -o IdentitiesOnly=yes -i "$env:USERPROFILE\.ssh\taskhub_worker_ed25519" '用户名@目标虚拟IP' whoami
```

<a id="github"></a>

## 在每台需要拉代码的机器配置 GitHub SSH

以下命令用 **实际执行 Git 的账号**运行，包括 Worker 计划任务账号或生产宿主机更新代理账号。使用独立的 GitHub 密钥，设备入站授权沿用上一节的专用密钥。

```powershell
$sshDir = Join-Path $env:USERPROFILE '.ssh'
New-Item -ItemType Directory -Force -Path $sshDir | Out-Null
$githubKey = Join-Path $sshDir 'github_key'
if (!(Test-Path -LiteralPath $githubKey) -and !(Test-Path -LiteralPath "$githubKey.pub")) {
    ssh-keygen.exe -t ed25519 -C 'taskhub-github' -f $githubKey
}
Get-Content -LiteralPath "$githubKey.pub" | Set-Clipboard
notepad.exe (Join-Path $sshDir 'config')
```

将公钥添加到 GitHub 的 **Settings → SSH and GPG keys → New SSH key**，选择 **Authentication Key**。只需拉取的部署节点也可由仓库管理员配置只读 Deploy Key。合并以下配置到无扩展名的 `.ssh\config`，保留其他主机配置。 [GitHub 公钥配置](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/adding-a-new-ssh-key-to-your-github-account)

```sshconfig
Host github.com
    HostName github.com
    User git
    IdentityFile ~/.ssh/github_key
    IdentitiesOnly yes
```

```powershell
ssh.exe -G github.com | Select-String 'hostname|identityfile|identitiesonly'
ssh.exe -T git@github.com
git ls-remote --exit-code git@github.com:no-needle/waai_automation.git refs/heads/main
git clone --branch main git@github.com:no-needle/waai_automation.git D:\waai_automation
```

已有仓库时进入目录，用 `git remote get-url origin` 检查地址，确需切换时执行 `git remote set-url origin git@github.com:no-needle/waai_automation.git`。首次连接先核对 GitHub 官方主机指纹。提示认证成功但 GitHub 不提供 shell 属于正常结果，仓库能否读取以 `git ls-remote` 为准。 [GitHub SSH 测试](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/testing-your-ssh-connection) · [GitHub 主机指纹](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)

出现 `Permission denied (publickey)` 时，用 `ssh.exe -vT git@github.com` 查找 `Reading configuration data` 和 `Offering public key`，同时检查文件是否误存为 `config.txt`。如果收到认证成功但仓库读不到，检查 GitHub 账号或 Deploy Key 是否有该仓库的读取权限。如果 TCP 22 网络不通，按官方方式测试 SSH 443。 [GitHub SSH 443](https://docs.github.com/en/authentication/troubleshooting-ssh/using-ssh-over-the-https-port)

## 生产部署进阶操作

已有生产机日常操作只需看[快速操作](#quick-start)。下面按需查阅，Bash 和 PowerShell 命令只选一组。

[数据库与 Redis](#2-准备生产配置) · [启动参数](#3-启动并验收生产栈) · [公网转发](#配置公网-nginx-与内网穿透) · [更新代理](#首次启用) · [回滚](#失败后怎么处理) · [MeshCentral](#可选-meshcentral) · [数据迁移](#7-从旧-sqlite-迁入-mysql)

## 1. 定位服务和数据

- **Web 容器 `web`**由 Nginx 提供静态管理页，把浏览器管理 API、Worker 接口和 WebSocket 同源转发给 Server。默认发布到宿主机 `127.0.0.1:18088`，供同机穿透客户端和更新代理访问。
- **Server 容器 `server`**运行单实例 FastAPI。任务、租约、设备、店铺、用户权限和更新批次都写入 MySQL 调度库。运行日志使用 `taskhub_logs` 卷，`taskhub_data` 卷用于保留旧 SQLite 和迁移。
- **MySQL `mysql`**可同时承载独立的调度库和业务库。Server 使用 `TASKHUB_MYSQL_*` 连接调度库，Worker 使用 `MYSQL_*` 连接业务库，用于接码或上架结果写回。同机数据服务将两个库都存到 `mysql_data` 卷，外置实例由数据库运维维护。
- **Redis**通过 Pub/Sub 转发任务事件，唤醒等待领单的请求并触发 WebSocket 刷新。Redis 中断时，Server 仍使用 MySQL 保存任务、回查和领取。重新订阅后，管理页会补查当前列表。项目自管的 Redis 将 AOF 写入 `redis_data` 卷。
- **Windows Worker**连接 TaskHub HTTPS 入口，使用本机 Chrome、浏览器 profile 和平台账号。飞书查询、素材下载和平台提交由执行设备完成，Worker 访问 MySQL 走生产内网。
- **可选 MeshCentral 容器 `meshcentral`**通过独立的 HTTPS 域名接入浏览器与 Worker 上的 Agent。启用时由 Server 调用内置 MeshCtrl 签发远程桌面分享链接，MeshCentral 自己持久化设备组、账号和服务器身份。 [部署和验收](#可选-meshcentral)

各模式都加载 [基础编排](../deploy/docker/compose.yaml)。根据下节选择附加文件。Server 从容器内解析 MySQL 和 Redis 地址，Worker 从自身网络解析业务 MySQL 地址。

## 2. 准备生产配置

将 [Compose 环境变量示例](../deploy/docker/compose.env.example) 复制到仓库外，例如 Linux 的 `/etc/taskhub/compose.env` 或 Windows 的 `D:/TaskHubConfig/compose.env`。部署账户应能读取配置，实际密钥留在部署机器。已有部署先用 `docker compose ls` 确认项目名，升级、恢复及宿主机代理使用同一个项目名，避免关联到新的空卷。

- **应用入口。** `TASKHUB_HTTP_BIND` 和 `TASKHUB_HTTP_PORT` 对应 Docker 宿主机的 Web 发布地址。穿透客户端与 Docker 同机时，保留默认 `127.0.0.1:18088`。公网 Nginx 通过虚拟网直连时，将 Web 绑定到部署宿主机的实际虚拟 IP，并按实际来源收窄防火墙。宿主机更新代理也从这两个变量读取本机 Web 地址。
- **认证。** `TASKHUB_TOKEN` 与 Worker 一致。`TASKHUB_JWT_SECRET` 每次重建保持同一个值。`TASKHUB_ADMIN_USER` 和 `TASKHUB_ADMIN_PASSWORD` 用于初始化空库，已有账户由后台维护。容器默认关闭样例任务。
- **旧渠道。** 生产的「渠道队列」默认通过当前 Server 查询原网关 `https://hub.waai.space`。填写旧网关的 `TASKHUB_LEGACY_TOKEN`，或沿用 Compose 部署环境里影刀使用的 `GATEWAY_TOKEN`。两者均配置时优先使用 `TASKHUB_LEGACY_TOKEN`，由 Server 通过 `X-Auth-Token` 发送给旧网关。可用 `TASKHUB_LEGACY_BASE_URL` 指定其他可达入口。重建 Server 后请求 `/api/admin/product-tasks`，确认响应的 `source` 为 `legacy`。
- **MySQL 调度库。** 使用 `TASKHUB_DB_BACKEND=mysql` 和 `TASKHUB_MYSQL_*`。同一 Compose 的服务器地址填 `mysql`，端口 `3306`，库名默认 `taskhub`，账号默认 `taskhub_scheduler`。填入专用账号密码，并在 Server 首次启动前按下一节创建库和账号。外置实例填写容器可达的主机与端口。
- **MySQL 业务库。** 加载 `compose.mysql.yaml` 或 `compose.data.yaml` 时填 `MYSQL_ROOT_PASSWORD`、`MYSQL_DATABASE`、`MYSQL_USER` 和 `MYSQL_PASSWORD`。默认绑定 `127.0.0.1:3306`。确需跨机访问时，用 `MYSQL_BIND` 绑定宿主机内网地址，仅向授权的 Worker 开放 TCP 3306。Worker 的 `MYSQL_HOST` 填该内网地址或可解析域名。空 MySQL 卷会初始化业务库和账号，已有卷沿用原库和账号。短信、商品链接和规格等业务表按生产备份或业务表结构准备。

### 远程 MySQL，TaskHub 自管 Redis

生产默认从 Compose 环境读取 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PASSWORD` 和 `MYSQL_CONNECT_TIMEOUT`。可直接沿用现有配置，只要这些变量在 Compose 进程环境或部署命令 `--env-file` 指定的文件中。非空的对应 `TASKHUB_MYSQL_*` 优先。调度库名由 `TASKHUB_MYSQL_DATABASE` 指定，默认 `taskhub`。首次部署须提前建库，并给实际使用的账号授予调度库权限。

加载基础编排和 [独立 Redis 编排](../deploy/docker/compose.redis.yaml)。确认远程地址和端口可从 Server 容器访问。使用独立调度账号时，在部署环境文件中填写 `TASKHUB_MYSQL_USER` 和 `TASKHUB_MYSQL_PASSWORD`。Worker 仍通过各自的 `MYSQL_*` 配置访问业务库。

```dotenv
MYSQL_HOST=mysql.example.internal
MYSQL_PORT=3306
TASKHUB_REDIS_URL='redis://:ENCODED_PASSWORD@redis:6379/0'
TASKHUB_REDIS_CHANNEL=taskhub:prod:events:v1
```

Redis 仅通过项目网络提供 `redis:6379`，使用项目内 `redis_data` 持久卷。将仓库外 Redis 配置文件的**绝对路径**填到 `REDIS_CONFIG_PATH`，例如 `/etc/taskhub/redis.conf` 或 `D:/TaskHubConfig/redis.conf`。配置文件须允许容器内 Redis 用户读取。填写同一密码时，Redis 配置使用原始值，`TASKHUB_REDIS_URL` 使用百分号编码后的值。

```conf
bind 0.0.0.0
protected-mode yes
requirepass REPLACE_WITH_A_STRONG_GENERATED_SECRET
appendonly yes
dir /data
```

### YFLMQ 同一 Docker 引擎，复用现有 Redis

在 YFLMQ（`10.1.0.7`）的 Docker 引擎上，加载基础编排和 [现有 Redis 编排](../deploy/docker/compose.existing-redis.yaml)。仅 `server` 加入外部网络 `redis-net`，同时保留项目默认网络供 Web 和可选的项目内 MySQL 通信。TaskHub 直接用容器名 `redis-copy` 访问 Redis。已有的 `redis-copy`、`redis-gateway`、`redis-net` 和各自的 `127.0.0.1` 端口绑定沿用现有部署。通过 `docker network inspect redis-net --format '{{range .Containers}}{{println .Name}}{{end}}'` 核对接入的容器名。

```dotenv
TASKHUB_REDIS_NETWORK=redis-net
TASKHUB_REDIS_URL='redis://:ENCODED_PASSWORD@redis-copy:6379/0'
TASKHUB_REDIS_CHANNEL=taskhub:prod:events:v1
```

在仓库外的 Compose 环境文件中替换 `ENCODED_PASSWORD`，对密码中的 URI 保留字符做百分号编码，保留外层单引号。使用专用 ACL 用户时，在冒号前填写百分号编码后的用户名，给该用户开通 `PING` 和生产通道的发布、订阅权限。共用 Redis 的各部署使用各自的通道名。

仍需访问旧渠道时，可配置 `TASKHUB_LEGACY_BASE_URL=http://redis-gateway:8000`。在同一环境文件中填入现有网关的 `TASKHUB_LEGACY_TOKEN`。HTTP 网关令牌和 Redis 认证密码分别管理。

MySQL 可以使用外置的专用调度库。需要把 MySQL 放到 TaskHub 项目内时，额外加载 [MySQL 编排](../deploy/docker/compose.mysql.yaml)，将 `TASKHUB_MYSQL_HOST` 设为 `mysql`。

### 保留已有的全套数据服务编排

同一项目同时托管 MySQL 和 Redis 的环境继续使用基础编排和 [全套数据服务编排](../deploy/docker/compose.data.yaml)，沿用原项目名、`mysql_data` 与 `redis_data`。配置 `TASKHUB_MYSQL_HOST=mysql`、`redis:6379` 的连接地址和 `REDIS_CONFIG_PATH`。MySQL、Redis 都由平台通过容器可访问地址独立托管的现有环境，可继续只加载基础编排。

## 3. 启动并验收生产栈

以下以新环境项目名 `taskhub` 为例。已有环境沿用实际项目名。按部署模式选择一组 `overlays`，启动、验收和恢复都使用同一组文件。启用远程桌面时先按第 6 节准备 MeshCentral 配置，再将该附加文件放在文件列表末尾。先确认仓库干净、`HEAD` 对应发布提交，再执行 `config -q` 检查配置。预检通过后继续，`-q` 避免将解析出的连接凭据打印到终端。

```bash
export TASKHUB_BUILD_REVISION="$(git rev-parse HEAD)"
taskhub_project=taskhub
taskhub_config=/etc/taskhub/compose.env

# 选择一种数据组合，再按需追加桌面服务。
# overlays=(compose.existing-redis.yaml)
overlays=(compose.redis.yaml)                      # 远程 MySQL + 自管 Redis
# overlays=(compose.mysql.yaml compose.existing-redis.yaml)  # 项目内 MySQL + YFLMQ Redis
# overlays=(compose.data.yaml)                       # 项目内 MySQL 和 Redis
# overlays=()                                       # 独立托管 MySQL 和 Redis，只加载基础编排
overlays+=(compose.meshcentral.yaml)              # 无需桌面时注释此行

stack=(--project-name "$taskhub_project" --env-file "$taskhub_config" -f deploy/docker/compose.yaml)
for file in "${overlays[@]}"; do
  stack+=(-f "deploy/docker/$file")
done
docker compose "${stack[@]}" config -q
```

```powershell
$taskhubConfig = 'D:/TaskHubConfig/compose.env'
$taskhubProject = 'taskhub'
$env:TASKHUB_BUILD_REVISION = (git rev-parse HEAD).Trim()

# 选择一种数据组合，再按需追加桌面服务。
# $taskhubOverlays = @('compose.existing-redis.yaml')
$taskhubOverlays = @('compose.redis.yaml')                       # 远程 MySQL + 自管 Redis
# $taskhubOverlays = @('compose.mysql.yaml', 'compose.existing-redis.yaml') # 项目内 MySQL + YFLMQ Redis
# $taskhubOverlays = @('compose.data.yaml')                        # 项目内 MySQL 和 Redis
# $taskhubOverlays = @()                                          # 独立托管 MySQL 和 Redis，只加载基础编排
$taskhubOverlays += 'compose.meshcentral.yaml'                  # 无需桌面时注释此行

$taskhubStack = @('--project-name', $taskhubProject, '--env-file', $taskhubConfig,
    '-f', 'deploy/docker/compose.yaml')
foreach ($file in $taskhubOverlays) { $taskhubStack += @('-f', "deploy/docker/$file") }
docker compose @taskhubStack config -q
if ($LASTEXITCODE -ne 0) { throw '配置校验失败，请先核对文件路径和必填变量' }
```

**常见启动错误**。出现 `no configuration file provided` 时，回到仓库根目录重新执行本节参数块。提示缺少令牌或密码时，检查 `--env-file` 文件和当前终端的同名环境变量。生产调度库名必须显式核对 `TASKHUB_MYSQL_DATABASE`，只改 `MYSQL_DATABASE` 不会切换容器的调度库。配置变更后用原参数重新执行 `up -d --wait server`，单纯 restart 不会加载新变量。

### 初始化调度库

加载 `compose.mysql.yaml` 或 `compose.data.yaml` 时，先启动项目内 MySQL，再进入 MySQL 客户端，按提示输入 `MYSQL_ROOT_PASSWORD`。外置实例由数据库管理员提前在选定实例创建专用库和账号，并向 Server 容器的实际来源开放访问。

```bash
docker compose "${stack[@]}" up -d --wait mysql
docker compose "${stack[@]}" exec -e MYSQL_HISTFILE=/dev/null mysql mysql -u root -p
```

```powershell
docker compose @taskhubStack up -d --wait mysql
docker compose @taskhubStack exec -e MYSQL_HISTFILE=/dev/null mysql mysql -u root -p
```

以下 SQL 对应 MySQL 8.4。将 `TASKHUB_SERVER_SOURCE` 替换为数据库看到的 Server 来源地址或网段。将密码占位值替换为与 `TASKHUB_MYSQL_PASSWORD` 一致的密码，在受控客户端中执行。已有调度库沿用原账号。

```sql
CREATE DATABASE taskhub CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
CREATE USER 'taskhub_scheduler'@'TASKHUB_SERVER_SOURCE' IDENTIFIED BY 'REPLACE_WITH_THE_TASKHUB_MYSQL_PASSWORD';
GRANT ALL PRIVILEGES ON taskhub.* TO 'taskhub_scheduler'@'TASKHUB_SERVER_SOURCE';
```

Server 首次启动会创建表和管理员。已有 SQLite 数据的环境先执行第 7 节迁移，再启动 Server。

### 启动应用

加载 `compose.redis.yaml` 或 `compose.data.yaml` 时，先用 `docker compose "${stack[@]}" up -d --wait redis`（Bash）或 `docker compose @taskhubStack up -d --wait redis`（PowerShell）启动项目内 Redis。启用远程桌面时，先按第 6 节单独启动 `meshcentral` 并完成账号配置，再启动 `server` 和 `web`。

```bash
docker compose "${stack[@]}" up -d --build --wait server web
docker compose "${stack[@]}" ps
curl -fsS http://127.0.0.1:18088/health
docker compose "${stack[@]}" exec -T server python -m taskhub_server.check_redis
```

```powershell
docker compose @taskhubStack up -d --build --wait server web
docker compose @taskhubStack ps
curl.exe -fsS http://127.0.0.1:18088/health
docker compose @taskhubStack exec -T server python -m taskhub_server.check_redis
```

上面的本机探测使用默认发布地址。若 Web 已绑定 `10.1.0.7` 或调整了端口，使用实际发布地址检查。

1. **Server 和 Web**检查 `/health` 的 `ok`。按本节设置 `TASKHUB_BUILD_REVISION` 构建的镜像还应返回对应的 `revision`。用 `docker compose @taskhubStack logs --tail 100 server web` 查看启动日志中的 `db=mysql` 和队列计数。
2. **MySQL**核对调度库的任务、设备和权限。用两个请求同时领取同一条隔离任务，确认只发给一个消费者。从 Worker 使用实际业务账号连接业务库，并检查短信、商品和规格相关表是否已就绪。
3. **Redis**上面的检查从 Server 容器使用实际连接配置执行 `PING`，再订阅 `TASKHUB_REDIS_CHANNEL`、校验回执并退订。检查的 Redis 操作仅限于认证、探测和订阅，可直接用于生产验证。检查通过后，可用一条隔离的测试任务验证页面刷新。`/health` 在 Redis 断开时仍可报告 MySQL 调度可用，Redis 连接以单独检查为准。

### 配置公网 Nginx 与内网穿透

公网 DNS 或现有边缘代理将 `taskhub.waai.space` 的访问导向公网 Nginx。示例适用于由 Nginx 终止 TLS 的入口，需提供该域名的有效证书链和私钥。先将原站点备份到 `include` 目录外。首次添加域名时，将示例放入主配置 `http` 块的 `include` 目录，例如 `/etc/nginx/conf.d/taskhub.waai.space.conf`。已有同名站点时，把示例的 `map` 和转发规则合入原配置，沿用当前 TLS 和证书续签配置。按现场设置日志路径及 `proxy_pass`。DNS 直接使用 Nginx 主机的 AAAA 记录时，同时验收 IPv6 监听与公网通路。 [外层 Nginx 示例](../deploy/nginx/taskhub.waai.space.conf.example)

- **经穿透客户端转发。** YFLMQ 上的穿透客户端将 HTTP 流量送到 Docker Web 的 `127.0.0.1:18088`。公网 Nginx 的 `proxy_pass` 使用其所在主机视角下的实际穿透入口。示例中的 `http://127.0.0.1:18088` 指公网侧的隧道监听，端口以现场配置为准。两处回环地址分别属于各自的主机。
- **经虚拟内网直连。** 公网 Nginx 所在主机已加入虚拟网且能访问 Docker 宿主机时（以下以 `10.1.0.7` 为例），可设 `proxy_pass http://10.1.0.7:18088`，同时将 `TASKHUB_HTTP_BIND` 设为 `10.1.0.7`，仅向反代的实际来源开放 Web 端口。先确认虚拟 IP 已就绪，再重新发布 `web`。

外层 Nginx 把原始路径和查询参数交给 Docker Web。容器内的 Nginx 提供 `/dispatch` 页面，并把 `/dispatch/next` 和 `/tasks/next` 等请求转发到项目网络内的 `server:8088`。公网反代和中间的 HTTP 代理都应透传 `/api/ws` 的 WebSocket Upgrade，将读取超时设为至少 180 秒，留出 Worker 最长 120 秒的领单等待时间。关闭代理访问日志或只记录不含查询参数的路径，避免记录 `/api/ws` 的登录令牌。

### 验收公网入口与回滚

1. **核对两段回源。** 从 YFLMQ 检查 Web 的实际发布地址，再从公网 Nginx 主机请求它实际使用的上游。以下使用两端同为 `18088` 的隧道示例。两次 `/health` 都应返回 `ok: true`。带提交标识的镜像还应返回相同的 `revision`。

   ```bash
   # 在 YFLMQ 执行。本机是 Windows 时使用 curl.exe。
   curl -fsS http://127.0.0.1:18088/health

   # 在公网 Nginx 主机执行，按实际 proxy_pass 替换地址和端口。
   curl -fsS -H 'Host: taskhub.waai.space' http://127.0.0.1:18088/health
   ```

2. **校验配置并从公网探测。** 安装站点配置后，在 Nginx 主机执行 `sudo nginx -t`，通过后执行 `sudo systemctl reload nginx`。用实际服务管理方式执行等效重载。再从公网或实际 Worker 网络确认 DNS 返回预期公网地址，HTTPS 校验证书成功且后台首页返回 `200`，健康接口与本机探测一致。按示例开启 HTTP 跳转时，HTTP 应返回 `308`，`Location` 应保留路径。

   ```bash
   nslookup taskhub.waai.space
   curl -sS -I http://taskhub.waai.space/health
   curl -fsS -o /dev/null -w 'HTTP %{http_code}\n' https://taskhub.waai.space/
   curl -fsS https://taskhub.waai.space/health
   ```

3. **核对 WebSocket 和一次 Worker 领单。** 打开浏览器网络面板，登录公网后台并进入「任务管理」，在 WS 分类确认 `wss://taskhub.waai.space/api/ws` 握手返回 `101`，收到 `hello` 消息。按第 4 节从一台独立 Windows Worker 启动 Scheduler，使用仅指派给该设备的隔离测试任务，确认设备心跳、领取和结果回传，以及页面收到状态变化。需要验收空队列长轮询时，在未启用批次更新的测试设备上运行 `python -m scheduler --wait 120`，确认空等到期后能继续轮询。排查时仅记录状态码和消息类型。
4. **入口回滚。** 公网验证失败时，恢复上一个站点配置。首次接入时撤下刚启用的站点文件。再次执行 `sudo nginx -t`，确认通过后重载，复查原入口和 YFLMQ 本地 `/health`。若公网返回 `502` 或 `504`，从公网 Nginx 主机重试实际隧道监听的 `/health`，再依次核对隧道和 Docker Web。

## 4. 接入 Windows Worker

按[安装并启动 Windows Worker](#worker)操作。飞书工作流见[创建任务接口](飞书工作流创建TaskHub任务.md)。

## 5. 用「更新并重启」升级 Docker Server

在「设备管理 → 更新并重启」选择「更新 Server」。Server 暂停新领取并等待在跑任务结束。宿主机代理通过 SSH 获取本机发布分支，重建 **Server 和 Web 两个容器**，等健康接口返回本次构建的版本后上报完成。新 Server 从原 MySQL 调度库读取维护状态，解除全局暂停。各 Worker 通过[独立更新入口](#发起批次)操作，单机暂停继续生效。SQLite 首次切换须按第 7 节在维护窗口手工执行。

### 首次启用

1. **宿主机准备部署仓库。** 使用专用于部署的干净工作区，预先配置可免交互访问的 SSH `origin` 和 `known_hosts`。运行代理的用户须能访问这份仓库、配置文件与本机 Docker。代理留在宿主机，应用容器通过有限的轮询接口交接更新动作。
2. **设置更新密钥和目标分支。** 在部署用的 Compose 环境文件填 `TASKHUB_UPDATE_DOCKER_KEY`（独立强随机密钥，至少 24 字符）和 `TASKHUB_UPDATE_BRANCH`（默认 `main`）。需要管理 Worker 更新时再填 `TASKHUB_UPDATE_WORKER_KEYS`，内容为各设备独立密钥的 JSON。每台 Windows Worker 配置匹配的 `TASKHUB_UPDATE_WORKER_KEY`、自己的发布分支和本机重启方式。
3. **先手工部署一版带提交标识的镜像。** 初次启用代理或首次切换 Compose 附加文件前，完成正在进行的更新批次，安排独立维护窗口，暂停新投递和新领取并等待在跑任务结束。使用原项目名，在部署仓库所选的发布提交上执行第 3 节的预检、启动和验收。核对 `/health` 的发布提交和 Redis 检查结果，再按对应参数启动或重启宿主机代理。后续批次沿用这组附加文件和配置。

4. **启动宿主机代理。** 在宿主机用 Python 3.12 或更高版本运行代理，将仓库、环境文件、状态目录和项目名换成实际值。代理按目标提交的干净归档构建镜像，由宿主机服务管理器常驻。代理按 Compose 的 `TASKHUB_HTTP_BIND` 和 `TASKHUB_HTTP_PORT` 访问本机 Web（默认 `http://127.0.0.1:18088`），用于轮询并检查发布后的 `/health`。代理程序本身随宿主机运维版本更新。按第 3 节选择的附加文件设置参数。

   - YFLMQ 复用现有 Redis 使用 `--with-existing-redis`。
   - 远程 MySQL 和项目内 Redis 使用 `--with-redis`。
   - 项目内 MySQL 和 YFLMQ Redis 使用 `--with-mysql --with-existing-redis`。
   - 已有全套数据服务编排使用 `--with-data`。
   - 只加载基础编排时，保留示例到状态目录参数即可。
   - 启用 MeshCentral 时追加 `--with-meshcentral`，可与上述任一数据服务模式搭配。日常批次重建 `server web`，运行中的 MeshCentral 及其持久化数据继续使用。

以下命令以项目内 Redis 并启用 MeshCentral 为例。按实际编排选择参数。

```bash
python3 deploy/docker/update_host.py --repo /opt/TaskHubDeploy --env-file "$taskhub_config" \
  --project-name "$taskhub_project" --state-dir /var/lib/taskhub/update --with-redis --with-meshcentral
```

```powershell
python deploy/docker/update_host.py --repo D:/TaskHubDeploy --env-file $taskhubConfig `
    --project-name $taskhubProject --state-dir D:/TaskHubData/update --with-redis --with-meshcentral
```

5. **检查设备页。** 弹窗应显示 Docker 模式、Server 镜像版本和宿主机代理在线状态。Docker Server 的路径由宿主机参数管理，网页填写选中 Worker 的代码目录，重启任务名由 Worker 本机配置。代理离线或镜像缺提交标识时，仍可单独更新 Worker。

### 失败后怎么处理

- **宿主机预检失败。** 先看后台给出的错误阶段，再查代理本机日志、仓库状态、SSH、远端分支及 Compose 项目名。修复后可重试，尚未下发重建命令时也可以结束维护。
- **Worker 更新失败。** 在对应设备行重试或结束更新。该设备的失败不影响 Server 重建和其他设备更新。[检查重启方式和领单状态](#更新失败后能否领单)。
- **容器构建或启动失败。** 代理会记录失败并保持维护。旧 Server 仍可访问时，在修复后从页面重试。旧 Server 已不可访问时，确认数据库兼容后，用代理状态目录中的 `rollback-<批次>` 恢复应用镜像。

恢复使用第 3 节的项目名、环境文件和原附加文件列表，路径统一改为恢复包目录，最后加载 `images.yaml`。恢复包包含 `extends` 引用的相邻文件。使用 `compose.data.yaml` 时，把配套的 `compose.mysql.yaml` 和 `compose.redis.yaml` 留在同一目录，由 `extends` 读取。使用 MeshCentral 时，保留恢复包中的 `compose.meshcentral.yaml`、原数据目录和 MeshCentral 环境配置。下列命令恢复应用镜像，MeshCentral 自身的备份恢复见第 6 节。将示例的批次 ID 换成实际值，`config -q` 通过后再重建应用容器。

```bash
rollback=/var/lib/taskhub/update/rollback-替换成批次ID
rollback_stack=(--project-name "$taskhub_project" --env-file "$taskhub_config" -f "$rollback/compose.yaml")
for file in "${overlays[@]}"; do
  rollback_stack+=(-f "$rollback/$file")
done
rollback_stack+=(-f "$rollback/images.yaml")
docker compose "${rollback_stack[@]}" config -q
docker compose "${rollback_stack[@]}" up -d --no-build --pull never --no-deps --force-recreate --wait --wait-timeout 120 server web
```

```powershell
$rollback = 'D:/TaskHubData/update/rollback-替换成批次ID'
$rollbackStack = @('--project-name', $taskhubProject, '--env-file', $taskhubConfig, '-f', "$rollback/compose.yaml")
foreach ($file in $taskhubOverlays) { $rollbackStack += @('-f', "$rollback/$file") }
$rollbackStack += @('-f', "$rollback/images.yaml")
docker compose @rollbackStack config -q
docker compose @rollbackStack up -d --no-build --pull never --no-deps --force-recreate --wait --wait-timeout 120 server web
```

对已迁入 MySQL 的两个兼容版本，恢复旧镜像时沿用原调度库连接配置，维护状态也从该库加载。恢复访问后检查版本，再以原目标完成批次或按实际数据库兼容情况处理。跨后端切换的回退按第 7 节执行。

## 6. 备份、恢复与远程桌面

### 持久卷与恢复验收

- **MySQL 调度库。** 备份专用 schema 的结构、数据与配套授权，另行归档 `taskhub_logs`。恢复时停止 Server 和 Worker 领单，将快照还原到目标调度库，核对账号授权与 `TASKHUB_MYSQL_*`，再启动一个 Server。验证任务、用户角色、设备、店铺和更新状态后恢复 Worker。
- **MySQL 业务库。** 分开备份业务表和业务账号授权。恢复演练至少核对短信、商品和规格相关表，使用 Worker 实际账号验证连接和权限。
- **Redis 数据服务。** 备份认证配置和其他业务需要的持久数据。TaskHub 恢复后重新订阅通道并回查 MySQL，验收时确认页面刷新和 Worker 领取均可用。
- **部署标识。** 保存项目名、运行提交、镜像标识和约定配置位置。日常重建保留命名卷。带 `-v` 的 `docker compose down -v` 会删除该 Compose 项目管理的卷。

### 可选 MeshCentral

在基础编排和所选 MySQL、Redis 编排后加载 [MeshCentral 编排](../deploy/docker/compose.meshcentral.yaml)。`TASKHUB_MESH_VERSION` 默认 `1.3.2`，同时固定官方 MeshCentral 基础镜像和 Server 镜像内的 npm MeshCtrl 版本。`server-meshcentral` 构建目标提供 Node.js 和可信 CA，编排会自动设置 `TASKHUB_MESHCTRL_PATH`。MeshCentral 镜像将远程桌面自动连接和快照脚本放在 `/opt/taskhub-mesh-web/scripts/custom.js`。

#### 准备域名、证书和持久化配置

给 MeshCentral 配置独立域名和匹配的可信证书链。操作员浏览器、TaskHub Server 容器、MeshCentral 容器及 Windows Worker 均需通过实际域名访问同一 HTTPS 入口。示例中的 `mesh.example.internal` 需替换为实际域名，正常部署使用公网信任的证书。若使用私有 CA，通过本地 Compose 附加配置把已核验的 CA 证书只读挂到 `server`，并将 `NODE_EXTRA_CA_CERTS` 指向容器内路径。按各自的环境要求配置信任并验收浏览器和 Agent。

新部署创建一个仓库外的持久化目录，预先将配置示例复制为 `config.json`。该目录由运维账号和容器访问，须允许容器写入配置、数据库和密钥。已有 MeshCentral 实例按下文迁移，保留原数据和密钥。

```bash
mesh_data_dir=/var/lib/taskhub/meshcentral-data
mkdir -p "$mesh_data_dir"
if [ ! -e "$mesh_data_dir/config.json" ]; then
  cp deploy/docker/meshcentral.config.example.json "$mesh_data_dir/config.json"
fi
```

```powershell
$meshDataDir = 'D:/TaskHubData/meshcentral-data'
New-Item -ItemType Directory -Force $meshDataDir | Out-Null
$meshConfig = Join-Path $meshDataDir 'config.json'
if (-not (Test-Path -LiteralPath $meshConfig)) {
    Copy-Item -LiteralPath 'deploy/docker/meshcentral.config.example.json' -Destination $meshConfig
}
```

在仓库外的 Compose 环境文件填以下变量。Windows 将示例目录替换成 Windows 命令所用的绝对路径。`TASKHUB_MESH_URL` 填根地址，使用 HTTPS 且无子路径、查询参数或片段。

```dotenv
TASKHUB_MESH_URL=https://mesh.example.internal
TASKHUB_MESH_DATA_DIR=/var/lib/taskhub/meshcentral-data
TASKHUB_MESH_VERSION=1.3.2
TASKHUB_MESH_BIND=127.0.0.1
TASKHUB_MESH_PORT=18443
```

修改持久化目录的 `config.json`。`settings.cert` 填实际主机名，默认域下的 `certUrl` 填该 HTTPS 入口。MeshCentral 通过它读取 Agent 实际看到的外层 TLS 证书。`port` 保持容器的 HTTP 监听端口 `4430`，`aliasPort` 对应外部 HTTPS 端口 `443`。`allowedFramingOrigins` 填 TaskHub 的完整来源，包括协议及适用的非默认端口。示例启用安全会话 Cookie 以支持 HTTPS 内嵌桌面。使用镜像自带脚本时保留示例的 `webPublicPath`。 [MeshCentral 配置示例](../deploy/docker/meshcentral.config.example.json) · [MeshCentral 1.3.2 配置定义](https://github.com/Ylianst/MeshCentral/blob/1.3.2/meshcentral-config-schema.json)

MeshCentral 使用单独的 Docker 网络。默认网段和网关为 `172.30.87.0/24`、`172.30.87.1`，适用于转发请求在容器内呈现为该 Docker 网关的场景。若该网段与已有 Docker 或 VNT 路由重叠，在 Compose 环境文件调整 `TASKHUB_MESH_SUBNET` 和 `TASKHUB_MESH_GATEWAY`。`tlsOffload` 始终填 MeshCentral 容器实际见到的可信回源 IP。Docker Desktop 或公网 Nginx 跨机经 VNT 直连时，核对实际来源后填写，让 MeshCentral 只从该来源接受 HTTPS 转发头。

#### 启动、开户和绑定 Agent

将示例复制到公网 Nginx 的 `http` 配置加载目录，替换域名、证书路径和内网回源。已有同域名站点时合入现有配置。执行 `sudo nginx -t` 后重载。启动 MeshCentral 前先让外层 Nginx 接受该域名的 TLS 握手，供容器通过 `certUrl` 读取证书。沿途代理保留原 Host、HTTPS 转发头及 WebSocket Upgrade，隧道允许长连接。日志设置沿用示例，避免记录带临时凭据的桌面分享 URL。 [MeshCentral Nginx 示例](../deploy/nginx/meshcentral.conf.example)

- **经隧道。** YFLMQ 上的穿透客户端回源到本机 `127.0.0.1:18443`。示例 Nginx 的 `proxy_pass http://127.0.0.1:18443` 使用公网 Nginx 本机的隧道监听，按实际端口改写。
- **经 VNT 直连。** 公网 Nginx 能经 VNT 访问 Docker 宿主机时，将 `TASKHUB_MESH_BIND` 改为该主机的虚拟 IP（如 `10.1.0.7`），将 Nginx 的上游改为 `http://10.1.0.7:18443`。仅允许反代的实际来源访问该 HTTP 端口，按容器内看到的来源配置 `tlsOffload`。

空数据目录首次启动后，MeshCentral 允许创建第一个账号并将其设为管理员，即使示例已设置 `newAccounts: false`。初次启用 HTTPS 站点时，在 Nginx 临时只允许初始化管理员的来源访问。 [MeshCentral 1.3.2 首次开户规则](https://github.com/Ylianst/MeshCentral/blob/1.3.2/webserver.js#L1647-L1655)

按第 3 节构造包含 `compose.meshcentral.yaml` 的启动参数。先检查挂载目录中有已配置的 `config.json`，再运行预检并构建、启动 MeshCentral。

```bash
docker compose "${stack[@]}" config -q
docker compose "${stack[@]}" up -d --build --wait meshcentral
docker compose "${stack[@]}" ps meshcentral
docker compose "${stack[@]}" logs --tail 100 meshcentral
curl -fsS -H 'Host: mesh.example.internal' http://127.0.0.1:18443/health.ashx
```

```powershell
docker compose @taskhubStack config -q
docker compose @taskhubStack up -d --build --wait meshcentral
docker compose @taskhubStack ps meshcentral
docker compose @taskhubStack logs --tail 100 meshcentral
curl.exe -fsS -H 'Host: mesh.example.internal' http://127.0.0.1:18443/health.ashx
```

上面请求应返回 `ok`。按现场替换 `Host`、发布地址和端口。检查日志中的 `Loaded web certificate`，确认已读取实际 HTTPS 入口的证书。

在 HTTPS 站点完成首次开户后，保留 `newAccounts: false`，再放开预定的操作员、Server 和 Agent 来源。用管理员创建设备组，建立具有目标组桌面分享权限的专用账号，保留桌面连接通知。

在仓库外的 Compose 环境文件设置 `MESHCTRL_LOGINUSER` 和 `MESHCTRL_LOGINPASS`。若用 MeshCentral 生成的 API 登录令牌，分别填该令牌提供的用户名和密码。两个值都由编排注入 `server`，用于远程桌面签发。凭据就绪后按第 3 节构建并启动 `server web`。已有部署首次启用时，在结束当前批次后的维护窗口执行，并在验收后用 `--with-meshcentral` 启动宿主机更新代理。

从 MeshCentral 的目标设备组下载 Windows Agent 安装包。容器首次启动可能从 GitHub 下载 Agent 文件，出口受限时提前按官方镜像说明准备对应版本的文件。安装后在 MeshCentral 确认节点在线，把该节点 ID 写入 TaskHub「设备管理 → 编辑 → 远程节点」。已有 Agent 先核对管理地址和分组。 [Windows Agent 安装与绑定](#安装并绑定-mesh-agent) · [MeshCentral Docker 说明](https://github.com/Ylianst/MeshCentral/tree/1.3.2/docker)

#### 验收远程桌面

1. 用浏览器访问 MeshCentral 的 HTTPS 根地址，确认域名、证书链和登录页。再从 Server 容器通过 Node 检查同一实际地址，HTTP 应返回 `200`。命令使用环境里的域名，输出状态码即可。

   ```bash
   docker compose "${stack[@]}" exec -T server node -e 'fetch(process.env.TASKHUB_MESH_URL).then(r => { console.log(r.status); if (!r.ok) process.exitCode = 1; }).catch(e => { console.error(e.cause?.code ?? e.message); process.exitCode = 1; })'
   ```

   ```powershell
   docker compose @taskhubStack exec -T server node -e 'fetch(process.env.TASKHUB_MESH_URL).then(r => { console.log(r.status); if (!r.ok) process.exitCode = 1; }).catch(e => { console.error(e.cause?.code ?? e.message); process.exitCode = 1; })'
   ```

2. 从一台 Windows Worker 确认实际 MeshCentral 域名可解析、443 可访问，Mesh Agent 服务在运行，节点在正确设备组内上线。另在 TaskHub 核对 Scheduler 心跳。
3. 用具备设备读取和管理权限的 TaskHub 账号，验证已绑定测试设备的「远程连接」能在设备页内自动连接，键鼠和全屏可用。浏览器网络面板应显示相应桌面 WebSocket 握手返回 `101`，卡片可收到桌面快照，按下方说明核对确认时间。另用缺少对应权限的账号确认服务端拒绝签发。排查时只记录状态码，分享链接包含临时凭据。
4. Agent 上线但桌面打不开时，核对 Server 访问 MeshCentral 的 HTTPS、专用账号的目标组分享权限及 TaskHub 节点 ID。浏览器若拒绝嵌入，再检查 `allowedFramingOrigins`、安全 Cookie 和浏览器的跨站 Cookie 策略。Agent 一直离线时，检查 Nginx 和隧道的 WebSocket、`certUrl` 读取的证书和 Agent 安装包使用的入口。Nginx 证书续签后同样验收 Agent 重连和桌面签发，确保 MeshCentral 已加载更新后的外层证书。

#### 迁移、备份与恢复 MeshCentral

迁移已有 MeshCentral 时，记录当前版本、域名和持久化路径，先用原版本和数据副本演练。正式切换时停止旧 MeshCentral 的写入，将整个 `meshcentral-data` 目录及现有文件、Web 定制、备份、录屏复制到目标持久化存储。保留原有数据库、配置、服务器身份的证书和私钥；使用外置数据库时同时备份该库，并沿用对应的连接和解密配置。保持原 Agent 访问域名及相关服务身份，按容器布局合并 TLS 回源和 Web 配置，确认挂载和权限后再切换流量。使用自有 `webPublicPath` 时，将所需文件和合并过 TaskHub 逻辑的 `scripts/custom.js` 一起放入可持久化的容器目录。没有迁移原服务身份或入口时，应按 Agent 重接入流程安排设备切换。

备份 `TASKHUB_MESH_DATA_DIR`、仓库外的 Compose 环境文件和 Nginx 配置及证书，并归档项目的 `meshcentral_files`、`meshcentral_web`、`meshcentral_backups`、`meshcentral_recordings` 命名卷。停写后获取一致性副本，私钥和数据库备份按凭据管理。恢复时使用同一项目名、MeshCentral 镜像版本和持久化目录，将副本恢复到对应位置，先启动 `meshcentral` 核对原节点、设备组和 Agent 重连，再验证 TaskHub 远程桌面。

TaskHub 应用批次与 MeshCentral 服务版本分别维护。MeshCentral 版本变更安排独立维护窗口，备份数据后更新 `TASKHUB_MESH_VERSION`，在同一份编排重建 MeshCentral 和带配套 CLI 的 Server，执行本节验收。MeshCentral 版本变更失败时，使用切换前镜像和与该版本配套的数据副本恢复。仅回滚 TaskHub 应用时，按第 5 节恢复 `server web`。

## 7. 从旧 SQLite 迁入 MySQL

先用 SQLite 一致性备份在独立测试库演练。正式切换用维护窗口，暂停新投递和新领取，等待两个队列的执行中任务自然结束，确认已结束现有版本更新批次，再停旧网关和其他会写入 SQLite 的进程。目标 MySQL 调度库须为空，并保持目标 Server 停止。提前记录旧发布版本，使用 SQLite `.backup` 或 Python `sqlite3` 的备份接口将一致性副本保存在卷外。

旧 Server 已由 Docker 托管时，沿用原 Compose 项目名和 `taskhub_data` 卷，迁移容器通过 `/var/lib/taskhub/hub.db` 读取旧数据库。源文件和目录须允许镜像用户 UID/GID `10001` 读写，以便 SQLite 获得写锁。迁移用同一个 Server 镜像，由 `run --no-deps` 启动一次性容器，复用数据卷、网络和 `TASKHUB_MYSQL_*` 配置。先按第 3 节启动所选编排中的项目内数据服务，并确认调度库已就绪。

```bash
docker compose "${stack[@]}" stop web server
docker compose "${stack[@]}" build server
docker compose "${stack[@]}" run --rm --no-deps server python -m taskhub_server.migrate_mysql --source /var/lib/taskhub/hub.db
```

```powershell
docker compose @taskhubStack stop web server
docker compose @taskhubStack build server
docker compose @taskhubStack run --rm --no-deps server python -m taskhub_server.migrate_mysql --source /var/lib/taskhub/hub.db
```

旧 Server 在原生 Windows 或其他主机时，将停写后的 SQLite 一致性副本放到 Docker 宿主机单独目录，并让镜像用户可读写。在上述 `run` 命令的 `server` 前加 `-v /实际路径:/migration`，将源路径改为 `/migration/hub.db`。例如 Docker Desktop 的 PowerShell 可用 `-v 'D:/TaskHubData/migration:/migration'`。

迁移脚本持有 SQLite 写锁和 MySQL 调度库会话锁，逐表校验导入数据并输出行数。按退出码 `0` 和行数验收后，执行第 3 节的应用启动命令。先核对队列状态、租约、上下游、账号权限及历史日志，再放开生产领单。Redis 短时断开后应能继续领单，订阅恢复后任务页应补查。

若需回退，在恢复业务写入前将 Compose 环境中的 `TASKHUB_DB_BACKEND` 设为 `sqlite`，确保原 SQLite 文件位于同项目的 `taskhub_data` 卷并保留旧发布镜像。使用原生旧网关作为回退时直接从其原库恢复服务。MySQL 接收新写入后，应从 MySQL 备份或运行实例恢复对应进度，旧 SQLite 仅保留切换前的数据。

[当前数据库初始化](../taskhub_server/app/db.py) · [调度事务](../taskhub_server/app/store.py) · [WebSocket 事件分发](../taskhub_server/app/events.py)

## 可选的远程桌面联调

### 原生 Windows 联调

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
    "cert": "mesh.example.internal",
    "port": 18443,
    "redirPort": 0,
    "mpsPort": 0,
    "wanOnly": true,
    "allowedFramingOrigins": ["https://taskhub.waai.space"],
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

- `cert` 改成实际 MeshCentral 主机名。`allowedFramingOrigins` 填浏览器实际打开的 TaskHub 来源，包含协议和非默认端口。生产使用 `https://taskhub.waai.space`。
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

### 联调 TaskHub 内嵌远程桌面

原生启动 TaskHub Server 时，在 Server 进程环境中填写以下配置。`TASKHUB_MESHCTRL_PATH` 指向本机已安装的 MeshCtrl 脚本，系统需能运行 `node`。生产编排会注入镜像内的固定路径。

```dotenv
TASKHUB_MESH_URL=https://mesh.example.internal
TASKHUB_MESHCTRL_PATH=D:/MeshCentral/node_modules/meshcentral/meshctrl.js
MESHCTRL_LOGINUSER=<有目标设备组分享权限的专用账号>
MESHCTRL_LOGINPASS=<专用账号密码>
# MESHCTRL_TOKEN 对应账号登录所需的二次验证代码。
# 使用私有 CA 时，在启动 Node 前配置已核验的 CA 文件。
NODE_EXTRA_CA_CERTS=D:/MeshCentral/mesh-ca.crt
```

使用 MeshCentral 生成的 API 登录令牌时，将它提供的用户名、密码分别填到 `MESHCTRL_LOGINUSER`、`MESHCTRL_LOGINPASS`。Windows Worker 的 Mesh Agent 连接配置随安装包带入，远程桌面凭据保存在 Server 环境中。需要 Chrome 界面的 Worker 仍在目标用户交互会话运行，Mesh Agent 由 Windows 服务管理器托管。

原生联调时，将仓库里的 `taskhub_server/meshcentral/taskhub-desktop.js` 放到 MeshCentral 域的 `webPublicPath/scripts/custom.js`。已有自定义脚本时合并内容。生产 MeshCentral 镜像已包含这段脚本。重启相关服务后，用拥有设备读取和管理权限的 TaskHub 账号验收。

- 点「远程连接」，在设备页内自动连接桌面，验证键鼠和全屏。
- 切换「卡片」，检查画面确认时间。点击快照进入远控，用「流畅 / 均衡 / 高清」切换清晰度，确认点击位置与画面一致。

#### 桌面快照和远控提速

1. 更新 Server、Web 和 Windows Worker。启用 Redis，管理端和 Worker 通过 HTTPS 访问同一 TaskHub。复用设备更新密钥，确认设备已启用、绑定 Mesh 节点，且调度器运行在已登录用户的交互桌面。只给需要看桌面的人员授予设备读取和管理权限。
2. 画质按钮依赖新版 MeshCentral 自定义脚本。常规 Server 更新不会重建 MeshCentral。安排维护窗口，使用生产部署原有的 Compose 参数单独执行 docker compose @taskhubStack up -d --build --no-deps --wait meshcentral，期间远控会断开。流畅模式默认半分辨率，均衡为 75%，高清为原始分辨率。
3. 查看卡片时，浏览器通过 /api/ws/previews 订阅当前页。Worker 空闲约每 8 秒检查需求，收到需求后约每 3 秒采集主屏，静止时仅确认摘要。离开卡片后最后一位观看者的租约约 12 秒过期。Redis 最新一帧保留 60 秒，持久化文件和备份也可能包含屏幕内容。请提前告知设备使用者，避免展示敏感信息。Worker 设置 TASKHUB_PREVIEW=0 并重启可关闭主动上传，仍可使用原有 Mesh 预览。12 秒未收到快照时，页面尝试旧方式，此后每 30 秒重试。
4. 内网优先可在内网 DNS 把 Mesh 域名解析到局域网反向代理，VNT 客户端解析到 VNT 可达的代理地址，外网保持原解析。先确认代理在 443 提供该域名的有效证书、正确转发 WebSocket 并保留现有访问控制。若 43 只有 18443 端口，不能只改 DNS。先在一台操作机和一台 Worker 验证域名、证书、连接和延迟，失败时撤销内网解析。此方案仍通过 MeshCentral 中继，不保证点对点连接。

- Edge 提示页面不可用时，先直接访问 MeshCentral 根地址确认测试证书，再核对 TaskHub 来源白名单。重新连接会签发新的短时会话。

## 更新后的测试要点

1. 让两台测试 Worker 各领一条任务，同时保留排队和计划任务。启动 Server 更新，确认两个队列停止分发，旧任务能续租、回报并自然结束。
2. 分别模拟宿主机代理离线、Docker 工作区有改动、Worker 离线、本地文件冲突、分支无法快进、SSH 失败和重启权限不足。验证某台 Worker 失败后可结束或重试，也可直接选择其他设备。新尝试不受旧回报影响。
3. 让两台 Worker 使用不同提交，一台更新时发起 Server 更新。确认只在新进程回连后解除对应设备的暂停，Server 部署无需等待 Worker 版本对齐。从部署宿主机访问 Web 的本机 `/health`，再从 Worker 网络访问 `https://taskhub.waai.space/health`，两次应返回本次 Server 构建的 `revision`。
4. 使用网关口令尝试启动更新，应该返回拒绝。用其他设备的更新密钥轮询也应失败。核对网页代码目录与本机目录一致，重启任务取自本机配置。
5. 启用 MeshCentral 的测试环境在批次前后核对 `meshcentral` 容器 ID 和持久化挂载，例如用生产编排执行 `docker compose ps -q meshcentral`。通过更新后的管理端连接一台已绑定的测试 Agent，再用生成的恢复包演练应用回滚并复查远程桌面。
