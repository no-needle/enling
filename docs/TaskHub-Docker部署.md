# TaskHub 生产部署与运维

生产环境使用 Docker Compose 部署 TaskHub Server、管理前端、MySQL 和 Redis。需要操作 Chrome 的任务由独立 Windows Worker 执行。本文按当前分支的编排和实际连接关系说明安装、验收、更新及恢复。从部署仓库根目录执行命令。

开发机继续用本地 SQLite 做任务联调。环境隔离和生产调度存储的切换条件见 [开发与生产环境边界](开发与生产环境边界.md)。

Server 与 Worker 通过虚拟内网互访时，先核对虚拟 IP、入口绑定和实际来源地址。需要从管理节点远程登录 Worker 时，再按 [虚拟内网与 Windows SSH 接入手册](虚拟内网与Windows-SSH接入.md) 配置公钥和防火墙。

## 1. 定位服务和数据

- **Web 容器 `web`**由 Nginx 提供静态管理页，把浏览器管理 API、Worker 接口和 WebSocket 同源转发给 Server。默认发布到宿主机 `127.0.0.1:18088`，生产流量由 HTTPS 入口接收。
- **Server 容器 `server`**运行单实例 FastAPI。任务、租约、设备、店铺、用户、批次和更新时间当前仍由应用写入 SQLite 的 `/var/lib/taskhub/hub.db`，存放在 `taskhub_data` 卷。运行日志目录使用 `taskhub_logs` 卷。
- **MySQL `mysql`**是生产业务库。Worker 按实际业务配置读取接码表，抖店和天猫正式上架成功后可写商品及规格结果。数据在 `mysql_data` 卷，或在已有 MySQL 实例中由数据库运维维护。
- **Redis `redis`**由生产数据服务编排部署，AOF 文件写入 `redis_data` 卷。当前分支的 TaskHub 没有 Redis 客户端配置，队列领取、状态和 WebSocket 都按现有 Server 实现运行。
- **Windows Worker**连接 TaskHub HTTPS 入口，使用本机 Chrome、浏览器 profile 和平台账号。飞书查询、素材下载和平台提交由执行设备完成，Worker 访问 MySQL 走生产内网。

部署使用两份 Compose。[应用编排](../deploy/docker/compose.yaml)定义 Server、Web 与它们的卷，[数据服务编排](../deploy/docker/compose.data.yaml)定义 MySQL、Redis 与各自的卷。已经由生产平台单独托管 MySQL 和 Redis 时，应用侧只使用第一份文件，并让 Worker 配置已有 MySQL 的地址。

## 2. 准备生产配置

将 [Compose 环境变量示例](../deploy/docker/compose.env.example) 复制到仓库外，例如 Linux 的 `/etc/taskhub/compose.env` 或 Windows 的 `D:/TaskHubConfig/compose.env`。部署账户应能读取配置，实际密钥留在部署机器。已有部署先用 `docker compose ls` 确认项目名，升级、恢复及宿主机代理使用同一个项目名，避免关联到新的空卷。

- **应用入口。** `TASKHUB_HTTP_BIND` 和 `TASKHUB_HTTP_PORT` 对应宿主机的 Web 发布地址。HTTPS 入口与 Docker 在同一主机时，通常保留 `127.0.0.1:18088`。HTTPS 入口在另一主机或需要虚拟网直连时，绑定实际可达内网地址，再通过防火墙限制来源。
- **认证。** `TASKHUB_TOKEN` 与 Worker 一致。`TASKHUB_JWT_SECRET` 每次重建保持同一个值。`TASKHUB_ADMIN_USER` 和 `TASKHUB_ADMIN_PASSWORD` 用于初始化空库，已有账户由后台维护。容器默认关闭样例任务。
- **旧渠道。** 生产仍需查旧网关时填写 `TASKHUB_LEGACY_BASE_URL` 和 `TASKHUB_LEGACY_TOKEN`，同源管理 API 由当前 Server 提供。
- **MySQL。** 填 `MYSQL_ROOT_PASSWORD`、`MYSQL_DATABASE`、`MYSQL_USER` 和独立的 `MYSQL_PASSWORD`。需要跨机访问时用 `MYSQL_BIND` 绑定宿主内网地址，仅向授权的 Worker 开放 TCP 3306。Worker 的 `MYSQL_HOST` 填实际内网地址或可解析域名。容器服务名 `mysql` 适用于同一 Compose 网络。
- **Redis。** 容器内通过 `redis:6379` 访问，默认没有发布宿主机端口。配置文件放在仓库外，并把绝对路径填到 `REDIS_CONFIG_PATH`。有现成实例时沿用生产平台的 Redis 配置。下面是同机部署时的配置样例，先替换密码占位值。

```conf
bind 0.0.0.0
protected-mode yes
requirepass REPLACE_WITH_A_STRONG_GENERATED_SECRET
appendonly yes
dir /data
```

MySQL 镜像首次只创建指定的业务库和账号。短信、商品链接、规格等实际业务表需要从生产备份恢复或按业务提供的表结构初始化。镜像变量只在空数据卷首次初始化时生效，已有库账号变更按数据库运维流程执行。

## 3. 启动并验收生产栈

以下以新环境项目名 `taskhub` 为例，已有环境替换成已部署的项目名。若 MySQL、Redis 由生产平台独立托管，移除命令数组中数据服务的 `-f` 和文件路径。部署前检查仓库干净，镜像提交标识应对应实际构建的发布版本。

```bash
export TASKHUB_BUILD_REVISION="$(git rev-parse HEAD)"
stack=(--project-name taskhub --env-file /etc/taskhub/compose.env
  -f deploy/docker/compose.yaml -f deploy/docker/compose.data.yaml)
docker compose "${stack[@]}" config -q
docker compose "${stack[@]}" up -d --build --wait
docker compose "${stack[@]}" ps
curl -fsS http://127.0.0.1:18088/health
```

```powershell
$taskhubConfig = 'D:/TaskHubConfig/compose.env'
$taskhubProject = 'taskhub'
$env:TASKHUB_BUILD_REVISION = (git rev-parse HEAD).Trim()
$taskhubStack = @('--project-name', $taskhubProject, '--env-file', $taskhubConfig,
    '-f', 'deploy/docker/compose.yaml', '-f', 'deploy/docker/compose.data.yaml')
docker compose @taskhubStack config -q
docker compose @taskhubStack up -d --build --wait
docker compose @taskhubStack ps
curl.exe -fsS http://127.0.0.1:18088/health
```

启动后按实际绑定地址检查。生产 HTTPS 反代应保留 `/api/ws` 的 WebSocket Upgrade，并让读取超时覆盖 Worker 长轮询。容器内的 Nginx 已区分管理页 `/dispatch` 与 Worker API `/dispatch/next`。上游代理日志不要保存完整查询串，WebSocket 的查询参数使用登录令牌。

1. **Server 和 Web**检查 `/health` 的 `ok` 和构建时的 `revision`，从实际 HTTPS 域名登录后台，打开任务页并核对 WebSocket 连接。日志用相同项目参数执行 `docker compose @taskhubStack logs --tail 100 server web` 查看。
2. **MySQL**从 Worker 实测 TCP 3306，并用实际业务账号读测试表。能够登录数据库后还要检查短信和规格等表是否已就绪。
3. **Redis**在数据服务所在网络使用授权的 Redis 客户端执行 `PING`。同机 Compose 可用 `docker compose @taskhubStack exec redis redis-cli --askpass PING` 在提示中输入密码。预期返回 `PONG`。这是数据服务验收，TaskHub 当前不会向 Redis 发送任务命令。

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

启用后，在「设备管理 → 更新并重启」发起批次。Server 先暂停新领取并等待在跑任务结束。宿主机代理通过 SSH 查出目标分支的提交，选中的 Windows Worker 在目标提交上完成预检、快进和重启。随后宿主机重建 **Server 和 Web 两个容器**，等到健康接口返回目标版本才上报完成。新 Server 从原数据库卷读取维护状态，重新核验选中 Worker 后开放领单。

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

恢复旧镜像会复用原数据卷并保留维护状态。恢复访问后检查版本，再以原目标完成批次或按实际数据库兼容情况处理。部署过程中保留可恢复的数据库快照。

## 6. 备份、恢复与远程桌面

### 持久卷与恢复验收

- **TaskHub 状态。** 用 SQLite 一致性备份保留 `hub.db`。从旧 Windows Server 搬迁时，先排空在跑任务并结束旧维护批次，再在停写后创建备份，恢复到新部署的 `taskhub_data` 卷。容器以 UID/GID `10001` 运行，校验文件和目录可读写。重启后先检查历史任务、权限、设备和店铺，再恢复 Worker。日志卷 `taskhub_logs` 另行归档。
- **MySQL 业务库。** 按数据库团队的备份流程保存表结构、业务记录和授权配置。恢复演练至少核对短信、商品和规格相关表，使用 Worker 实际账号验证连接和权限。
- **Redis 数据服务。** 对生产已使用 Redis 的业务，备份持久化数据和配置文件，按自己的恢复流程验证数据和认证。TaskHub 调度恢复依赖自己的 SQLite 卷。
- **部署标识。** 保存项目名、运行提交、镜像标识和约定配置位置。日常重建保留命名卷。带 `-v` 的 `docker compose down -v` 会删除该 Compose 项目管理的卷。

### 可选 MeshCentral

当前标准 Server 镜像未包含 Node.js 和 MeshCentral CLI。需要从设备页远程连接时，单独部署 MeshCentral 和 Agent，再构建带 Node.js、可信 CA 与对应版本 `meshctrl.js` 的 Server 镜像。给容器进程注入 `TASKHUB_MESH_URL`、容器内的 `TASKHUB_MESHCTRL_PATH` 和所需 Mesh 凭据。操作员浏览器也须能访问并信任用于签发会话的 MeshCentral HTTPS 地址。 [MeshCentral 与 Agent 部署](../README.md#meshcentral-远程桌面)

## 7. TaskHub 存储迁移边界

当前生产可以同时运行 MySQL、Redis 和 TaskHub。TaskHub 任务状态切入 MySQL、事件分发切入 Redis，需要另行实现并测试。接入时应将调度持久数据和业务库分开管理，重做 MySQL 的事务并发约束，再用 Redis 跨实例传播状态变化。需要验证领取互斥、旧批次输入隔离、重复确认幂等、上下游创建、过期回收和 Redis 断线补查。

未来存储切换先在测试库演练迁移，核对任务和账号的行数、状态、时间及历史日志。正式切换时排空在跑任务，记录最后一个版本并保留可恢复备份。

[当前数据库初始化](../taskhub_server/app/db.py) · [调度事务](../taskhub_server/app/store.py) · [WebSocket 事件分发](../taskhub_server/app/events.py)
