# TaskHub 生产部署与运维

生产环境使用 Docker Compose 部署 TaskHub Server、管理前端、MySQL 和 Redis。需要操作 Chrome 的任务由独立 Windows Worker 执行。本文按当前分支的编排和实际连接关系说明安装、验收、更新及恢复。从部署仓库根目录执行命令。

接口测试使用隔离的 SQLite 库。原生开发 Server 复用仓库根 `.env` 中的 MySQL 和旧队列 Redis。 [开发与生产环境边界](开发与生产环境边界.md)

Server 与 Worker 通过虚拟内网互访时，先核对虚拟 IP、入口绑定和实际来源地址。需要从管理节点远程登录 Worker 时，再按 [虚拟内网与 Windows SSH 接入手册](虚拟内网与Windows-SSH接入.md) 配置公钥和防火墙。

## 1. 定位服务和数据

- **Web 容器 `web`**由 Nginx 提供静态管理页，把浏览器管理 API、Worker 接口和 WebSocket 同源转发给 Server。默认发布到宿主机 `127.0.0.1:18088`，生产流量由 HTTPS 入口接收。
- **Server 容器 `server`**运行单实例 FastAPI。任务、租约、设备、店铺、用户权限和更新批次都写入 MySQL 调度库。运行日志使用 `taskhub_logs` 卷，`taskhub_data` 卷用于保留旧 SQLite 和迁移。
- **MySQL `mysql`**可同时承载独立的调度库和业务库。Server 使用 `TASKHUB_MYSQL_*` 连接调度库，Worker 使用 `MYSQL_*` 连接业务库，用于接码或上架结果写回。同机数据服务将两个库都存到 `mysql_data` 卷，外置实例由数据库运维维护。
- **Redis `redis`**通过 Pub/Sub 唤醒等待领单的请求并触发 WebSocket 刷新，任务内容和领取结果以 MySQL 为准。连接中断时 Server 继续通过 MySQL 回查，重新订阅后管理页会补查当前列表。Redis AOF 文件写入 `redis_data` 卷。
- **Windows Worker**连接 TaskHub HTTPS 入口，使用本机 Chrome、浏览器 profile 和平台账号。飞书查询、素材下载和平台提交由执行设备完成，Worker 访问 MySQL 走生产内网。

生产应用始终使用 [应用编排](../deploy/docker/compose.yaml)。MySQL 和 Redis 可复用已有平台实例，或由同一项目加载 [数据服务编排](../deploy/docker/compose.data.yaml) 启动。Server 的两个连接地址从容器内解析，Worker 的业务 MySQL 地址从 Worker 所在网络解析。

## 2. 准备生产配置

将 [Compose 环境变量示例](../deploy/docker/compose.env.example) 复制到仓库外，例如 Linux 的 `/etc/taskhub/compose.env` 或 Windows 的 `D:/TaskHubConfig/compose.env`。部署账户应能读取配置，实际密钥留在部署机器。已有部署先用 `docker compose ls` 确认项目名，升级、恢复及宿主机代理使用同一个项目名，避免关联到新的空卷。

- **应用入口。** `TASKHUB_HTTP_BIND` 和 `TASKHUB_HTTP_PORT` 对应宿主机的 Web 发布地址。HTTPS 入口与 Docker 在同一主机时，通常保留 `127.0.0.1:18088`。HTTPS 入口在另一主机或需要虚拟网直连时，绑定实际可达内网地址，再通过防火墙限制来源。
- **认证。** `TASKHUB_TOKEN` 与 Worker 一致。`TASKHUB_JWT_SECRET` 每次重建保持同一个值。`TASKHUB_ADMIN_USER` 和 `TASKHUB_ADMIN_PASSWORD` 用于初始化空库，已有账户由后台维护。容器默认关闭样例任务。
- **旧渠道。** 生产仍需查旧网关时填写 `TASKHUB_LEGACY_BASE_URL` 和 `TASKHUB_LEGACY_TOKEN`，同源管理 API 由当前 Server 提供。
- **MySQL 调度库。** 使用 `TASKHUB_DB_BACKEND=mysql` 和 `TASKHUB_MYSQL_*`。同一 Compose 的服务器地址填 `mysql`，端口 `3306`，库名默认 `taskhub`，账号默认 `taskhub_scheduler`。填入专用账号密码，并在 Server 首次启动前按下一节创建库和账号。外置实例填写容器可达的主机与端口。
- **MySQL 业务库。** 加载数据服务编排时填 `MYSQL_ROOT_PASSWORD`、`MYSQL_DATABASE`、`MYSQL_USER` 和 `MYSQL_PASSWORD`。需要跨机访问时用 `MYSQL_BIND` 绑定宿主机内网地址，仅向授权的 Worker 开放 TCP 3306。Worker 的 `MYSQL_HOST` 填该内网地址或可解析域名。
- **Redis。** `TASKHUB_REDIS_URL` 填实际连接地址，同一 Compose 用 `redis://:密码@redis:6379/0`，密码内的 URI 保留字符需百分号编码。共用实例时，各环境分别设置 `TASKHUB_REDIS_CHANNEL`，并给 Redis 账号授予对应通道的发布和订阅权限。同机 Redis 仅在 Compose 网络访问，配置文件放在仓库外并允许容器内 Redis 用户读取，绝对路径填到 `REDIS_CONFIG_PATH`。使用下面的配置时，先替换密码占位值。

```conf
bind 0.0.0.0
protected-mode yes
requirepass REPLACE_WITH_A_STRONG_GENERATED_SECRET
appendonly yes
dir /data
```

MySQL 镜像空卷初始化时创建指定的业务库和账号。短信、商品链接、规格等业务表从生产备份恢复或按业务表结构初始化。已有 MySQL 数据卷沿用各库和账号，账号变更在 MySQL 中执行。

## 3. 启动并验收生产栈

以下以新环境项目名 `taskhub` 为例，已有环境替换成已部署的项目名。MySQL、Redis 由生产平台独立托管时，移除命令数组中数据服务的 `-f` 和文件路径，由平台提供数据服务并创建调度库。部署前检查仓库干净，镜像提交标识应对应实际构建的发布版本。

```bash
export TASKHUB_BUILD_REVISION="$(git rev-parse HEAD)"
stack=(--project-name taskhub --env-file /etc/taskhub/compose.env
  -f deploy/docker/compose.yaml -f deploy/docker/compose.data.yaml)
docker compose "${stack[@]}" config -q
```

```powershell
$taskhubConfig = 'D:/TaskHubConfig/compose.env'
$taskhubProject = 'taskhub'
$env:TASKHUB_BUILD_REVISION = (git rev-parse HEAD).Trim()
$taskhubStack = @('--project-name', $taskhubProject, '--env-file', $taskhubConfig,
    '-f', 'deploy/docker/compose.yaml', '-f', 'deploy/docker/compose.data.yaml')
docker compose @taskhubStack config -q
```

### 初始化调度库

加载数据服务编排时，先启动 MySQL 和 Redis，再进入 MySQL 客户端。按提示输入 `MYSQL_ROOT_PASSWORD`。外置实例由数据库管理员在选定实例执行下面的 SQL。

```bash
docker compose "${stack[@]}" up -d --wait mysql redis
docker compose "${stack[@]}" exec -e MYSQL_HISTFILE=/dev/null mysql mysql -u root -p
```

```powershell
docker compose @taskhubStack up -d --wait mysql redis
docker compose @taskhubStack exec -e MYSQL_HISTFILE=/dev/null mysql mysql -u root -p
```

在 MySQL 8.4 创建独立库和账号。替换占位密码，使其与 `TASKHUB_MYSQL_PASSWORD` 一致，并按实际部署限制账号的连接来源。已有调度库沿用原账号。

```sql
CREATE DATABASE taskhub CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_bin;
CREATE USER 'taskhub_scheduler'@'%' IDENTIFIED BY 'REPLACE_WITH_THE_TASKHUB_MYSQL_PASSWORD';
GRANT ALL PRIVILEGES ON taskhub.* TO 'taskhub_scheduler'@'%';
```

Server 首次启动会创建表和管理员。已有 SQLite 数据的环境先执行第 7 节迁移，再启动 Server。

### 启动应用

```bash
docker compose "${stack[@]}" up -d --build --wait server web
docker compose "${stack[@]}" ps
curl -fsS http://127.0.0.1:18088/health
```

```powershell
docker compose @taskhubStack up -d --build --wait server web
docker compose @taskhubStack ps
curl.exe -fsS http://127.0.0.1:18088/health
```

启动后按实际绑定地址检查。生产 HTTPS 反代应保留 `/api/ws` 的 WebSocket Upgrade，并让读取超时覆盖 Worker 长轮询。容器内的 Nginx 已区分管理页 `/dispatch` 与 Worker API `/dispatch/next`。上游代理日志不要保存完整查询串，WebSocket 的查询参数使用登录令牌。

1. **Server 和 Web**检查 `/health` 的 `ok` 和构建时的 `revision`。通过 HTTPS 登录后台并打开任务页，核对 WebSocket。用 `docker compose @taskhubStack logs --tail 100 server web` 查看启动日志中的 `db=mysql` 和队列计数。
2. **MySQL**核对调度库的任务、设备和权限。用两个请求同时领取同一条隔离任务，确认只发给一个消费者。从 Worker 使用实际业务账号连接业务库，并检查短信、商品和规格相关表是否已就绪。
3. **Redis**用同一网络内的授权客户端执行 `PING` 和 `PUBSUB NUMSUB`。同机部署执行 `docker compose @taskhubStack exec redis redis-cli --askpass PUBSUB NUMSUB taskhub:events:v1`，输入密码并按实际通道名检查至少有一个订阅者。变更一条隔离任务并观察已打开的任务页刷新。

## 4. 接入独立 Windows Worker

在 Worker 安装 Python 依赖和 Chrome，在仓库根目录的 `.env` 中写入实际管理入口、设备编号及业务数据库连接。同时参考各平台 `.env.example` 填业务账号或表定位。浏览器会话和 Session 保存在各机器本机。

```env
TASKHUB_BASE_URL=https://taskhub.example.internal
TASKHUB_TOKEN=填写与服务器一致的令牌
DEVICE_ID=worker-test-01

MYSQL_HOST=mysql.example.internal
MYSQL_DATABASE=taskhub_business
MYSQL_USER=taskhub_app
MYSQL_PASSWORD=填写业务账号密码
```

进入 Worker 仓库启动 `python -m scheduler`。需要看到 Chrome 界面时，在执行任务的 Windows 用户交互会话中托管。先看管理端设备心跳，再选一个隔离的测试任务核对领取、续租和结果回传。管理设备和店铺账号时核对登录设备限制。 [RPA 配置指南](爬虫与RPA脚本开发配置指南.md)

## 5. 用「更新并重启」升级 Docker Server

启用后，在「设备管理 → 更新并重启」发起批次。Server 先暂停新领取并等待在跑任务结束。宿主机代理通过 SSH 查出目标分支的提交，选中的 Windows Worker 在目标提交上完成预检、快进和重启。随后宿主机重建 **Server 和 Web 两个容器**，等到健康接口返回目标版本才上报完成。新 Server 从原 MySQL 调度库读取维护状态，重新核验选中 Worker 后开放领单。SQLite 首次切换须按第 7 节在维护窗口手工执行。

### 首次启用

1. **宿主机准备部署仓库。** 使用专用于部署的干净工作区，预先配置可免交互访问的 SSH `origin` 和 `known_hosts`。运行代理的用户须能访问这份仓库、配置文件与本机 Docker。代理留在宿主机，应用容器通过有限的轮询接口交接更新动作。
2. **设置更新密钥、目标分支和 Worker 密钥。** 在部署用的 Compose 环境文件填 `TASKHUB_UPDATE_DOCKER_KEY`（独立强随机密钥，至少 24 字符）、`TASKHUB_UPDATE_BRANCH`（默认 `main`）、`TASKHUB_UPDATE_WORKER_KEYS`（参加更新的各 Worker 的独立密钥 JSON）。每台 Windows Worker 仍要配匹配的 `TASKHUB_UPDATE_WORKER_KEY`、同一目标分支和本机重启计划任务。只更新 Docker Server 时可以不选 Worker。
3. **先部署一版带提交标识的镜像。** 执行第 3 节的生产启动命令，保留当前项目名、配置文件与数据服务编排，确认 `/health` 返回发布提交。初次启用前先在维护窗口排空队列和运行中的任务。

4. **启动宿主机代理。** 在宿主机用 Python 3.12 或更高版本执行下例，将仓库、环境文件、状态目录和项目名换成这个部署实际使用的值。有 MySQL 和 Redis 附加 Compose 时附加 `--with-data`。宿主机代理按目标提交的干净归档构建镜像，由宿主机服务管理器常驻。代理程序本身随宿主机运维版本更新。

```powershell
python deploy/docker/update_host.py --repo D:/TaskHubDeploy --env-file $taskhubConfig --project-name $taskhubProject --state-dir D:/TaskHubData/update --with-data
```

5. **检查设备页。** 弹窗应显示 Docker 模式、Server 镜像版本和宿主机代理在线状态。Docker Server 的路径由宿主机参数管理，网页只需要填写选中 Worker 的代码目录和计划任务。代理离线或者镜像缺提交标识时，Server 拒绝开启更新批次。

### 失败后怎么处理

- **宿主机预检失败。** 先看后台给出的错误阶段，再查代理本机日志、仓库状态、SSH、远端分支及 Compose 项目名。修复后可重试。Worker 尚未更新时也可以结束维护。
- **Worker 更新失败。** 先查设备在线、重启任务和实际运行版本，一直保留暂停领单，修复后按弹窗重试。仍需要 Worker 达到目标提交，才会重建 Server。
- **容器构建或启动失败。** 代理会记录失败并保持维护。旧 Server 仍可访问时，在失败原因修复后从页面重试。旧 Server 已不可访问时，用代理状态目录的 `rollback-<批次>` 恢复包，可在确认数据库仍兼容后重建为原镜像。以下示例包含数据服务编排，外置 MySQL、Redis 的环境移除恢复包内的 `compose.data.yaml` 项。

```powershell
$rollback = 'D:/TaskHubData/update/rollback-替换成批次ID'
docker compose --project-name $taskhubProject --env-file $taskhubConfig `
    -f "$rollback/compose.yaml" -f "$rollback/compose.data.yaml" -f "$rollback/images.yaml" `
    up -d --no-build --pull never --no-deps --force-recreate --wait --wait-timeout 120 server web
```

对已迁入 MySQL 的两个兼容版本，恢复旧镜像时沿用原调度库连接配置，维护状态也从该库加载。恢复访问后检查版本，再以原目标完成批次或按实际数据库兼容情况处理。跨后端切换的回退按第 7 节执行。

## 6. 备份、恢复与远程桌面

### 持久卷与恢复验收

- **MySQL 调度库。** 备份专用 schema 的结构、数据与配套授权，另行归档 `taskhub_logs`。恢复时停止 Server 和 Worker 领单，将快照还原到目标调度库，核对账号授权与 `TASKHUB_MYSQL_*`，再启动一个 Server。验证任务、用户角色、设备、店铺和更新状态后恢复 Worker。
- **MySQL 业务库。** 分开备份业务表和业务账号授权。恢复演练至少核对短信、商品和规格相关表，使用 Worker 实际账号验证连接和权限。
- **Redis 数据服务。** 备份认证配置和其他业务需要的持久数据。TaskHub 恢复后重新订阅通道并回查 MySQL，验收时确认页面刷新和 Worker 领取均可用。
- **部署标识。** 保存项目名、运行提交、镜像标识和约定配置位置。日常重建保留命名卷。带 `-v` 的 `docker compose down -v` 会删除该 Compose 项目管理的卷。

### 可选 MeshCentral

当前标准 Server 镜像未包含 Node.js 和 MeshCentral CLI。需要从设备页远程连接时，单独部署 MeshCentral 和 Agent，再构建带 Node.js、可信 CA 与对应版本 `meshctrl.js` 的 Server 镜像。给容器进程注入 `TASKHUB_MESH_URL`、容器内的 `TASKHUB_MESHCTRL_PATH` 和所需 Mesh 凭据。操作员浏览器也须能访问并信任用于签发会话的 MeshCentral HTTPS 地址。 [MeshCentral 与 Agent 部署](../README.md#meshcentral-远程桌面)

## 7. 从旧 SQLite 迁入 MySQL

先用 SQLite 一致性备份在独立测试库演练。正式切换用维护窗口，暂停新投递和新领取，等待两个队列的执行中任务自然结束，确认已结束现有版本更新批次，再停旧网关和其他会写入 SQLite 的进程。目标 MySQL 调度库须为空，并保持目标 Server 停止。提前记录旧发布版本，使用 SQLite `.backup` 或 Python `sqlite3` 的备份接口将一致性副本保存在卷外。

旧 Server 已由 Docker 托管时，沿用原 Compose 项目名和 `taskhub_data` 卷，迁移容器通过 `/var/lib/taskhub/hub.db` 读取旧数据库。源文件和目录须允许镜像用户 UID/GID `10001` 读写，以便 SQLite 获得写锁。迁移用同一个 Server 镜像，由 `run --no-deps` 启动一次性容器，复用数据卷、网络和 `TASKHUB_MYSQL_*` 配置。此时同机 MySQL 和 Redis 已按第 3 节启动。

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
