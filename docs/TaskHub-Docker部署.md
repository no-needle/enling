# TaskHub Docker 部署与生产数据方案

适用于 `codex/taskhub-managed-update` 当前代码。从仓库根目录执行下文命令。服务器需要 Docker 与 Compose，执行浏览器任务的设备继续使用 Windows Worker。

Server 与 Worker 通过虚拟内网互访时，先核对虚拟 IP、入口绑定和实际来源地址。需要从管理节点远程登录 Worker 时，再按 [虚拟内网与 Windows SSH 接入手册](虚拟内网与Windows-SSH接入.md) 配置公钥和防火墙。

## 当前可部署的拓扑

- **管理端和 TaskHub Server**用 Compose 启动。Nginx 提供编译后的 Vue 页面，并把管理 API、Worker 接口和 WebSocket 转发给 Python Server。Server 运行一个进程，任务数据与运行日志写入独立持久卷。
- **Windows Worker**从管理端相同的域名领取任务，使用本机 Chrome、浏览器 profile 和平台配置。多台 Worker 可以连同一套 Server。
- **MySQL**可以作为正式业务库，给 Worker 的短信查询、上架结果和规格写入使用。附加 Compose 可部署 MySQL 8.4，也可以直接接公司的内网实例。
- **Redis**可随附加 Compose 部署。当前 TaskHub 进程尚未连接 Redis。TaskHub 的任务、设备、店铺、用户、执行批次和维护状态仍使用 SQLite。生产要求这些数据必须落 MySQL 时，要完成下文的存储迁移后再切换。

## 1. 启动 TaskHub Server 和管理端

将 [环境配置示例](../deploy/docker/compose.env.example) 复制到仓库外，例如 `D:/TaskHubConfig/compose.env`。Linux 可换成本机绝对路径。填写强随机的网关令牌、JWT 密钥和管理员初始密码。网关令牌需要与 Worker 一致，JWT 密钥需要跨 Server 重启保持稳定。管理员初始密码用于初始化，已有账号密码在后台管理。

```powershell
$taskhubConfig = 'D:/TaskHubConfig/compose.env'
docker compose -f deploy/docker/compose.yaml --env-file $taskhubConfig config -q
docker compose -f deploy/docker/compose.yaml --env-file $taskhubConfig up -d --build
docker compose -f deploy/docker/compose.yaml --env-file $taskhubConfig ps
curl.exe -fsS http://127.0.0.1:18088/health
```

健康检查返回 `{"ok":true}` 后，打开 [TaskHub 本机管理端](http://127.0.0.1:18088)，用配置的管理员账号登录。样例任务在容器中默认关闭，业务应用仍会登记。路由测试可直接打开 `/dispatch`，它应显示任务管理页面；`/dispatch/next` 则会到任务 API。

Linux 服务器使用相同的 Compose 文件。例如把实际配置放到 `/etc/taskhub/compose.env` 后执行：

```bash
docker compose -f deploy/docker/compose.yaml --env-file /etc/taskhub/compose.env up -d --build
curl -fsS http://127.0.0.1:18088/health
```

生产环境让 HTTPS 入口转发到宿主机的 18088 端口，保持 WebSocket Upgrade，并让上游读取超时覆盖 Worker 的长轮询。入口反代如果和 Compose 部署在不同主机，可把 `TASKHUB_HTTP_BIND` 改成宿主机内网地址，并限制可访问来源。正常部署只需要暴露 Web 容器的端口。

### 已有 Windows Server 数据怎样带过去

先备份旧 SQLite，并记下旧 Server 的运行版本。迁移窗口内停止新任务入口，等在跑任务结束，退出任何仍处于维护的更新批次，再停止旧 Server 和新容器的 Server。使用 SQLite backup 或在旧服务停止后确认数据库已完成检查点，再把备份恢复到 `taskhub_data` 卷的 `hub.db`。新容器进程以 UID/GID `10001` 运行，需要能读写文件和目录。启动前保留一份原始备份。

首次启动检查历史任务、管理员、店铺和设备都能查询，再把 Worker 的网关地址指向新域名。日常备份应覆盖数据库卷和业务 MySQL。日志卷按需要归档。容器重建可以保留卷，执行 `docker compose down -v` 会删除这套项目的持久卷。

## 2. 启动 MySQL 和 Redis

已有生产 MySQL、Redis 时可以复用，本节适用于在同一宿主机用 Compose 起数据服务。MySQL 用有持久卷的数据库实例。如果 Worker 要从内网访问，把 `MYSQL_BIND` 设成宿主机内网地址，防火墙仅允许 Worker 网段访问 3306。当前项目的 MySQL 公共配置按默认 3306 连接。

在仓库外创建 Redis 私有配置文件，例如 `D:/TaskHubConfig/redis.conf`。替换下面的密码占位值，并把绝对路径填到 `REDIS_CONFIG_PATH`。Redis 没有映射宿主机端口，可在同一个 Compose 网络通过 `redis:6379` 访问。

```conf
bind 0.0.0.0
protected-mode yes
requirepass REPLACE_WITH_A_STRONG_GENERATED_SECRET
appendonly yes
dir /data
```

填写 `MYSQL_ROOT_PASSWORD` 和独立的业务账号密码 `MYSQL_PASSWORD`。再次执行命令时保持同一个 Compose 项目，默认项目名由第一份 Compose 文件决定。

```powershell
docker compose -f deploy/docker/compose.yaml -f deploy/docker/compose.data.yaml --env-file $taskhubConfig config -q
docker compose -f deploy/docker/compose.yaml -f deploy/docker/compose.data.yaml --env-file $taskhubConfig up -d --build
docker compose -f deploy/docker/compose.yaml -f deploy/docker/compose.data.yaml --env-file $taskhubConfig ps
```

MySQL 镜像首次创建的是业务库和业务账号。现有上架、规格和短信表需要从业务库备份恢复，或按业务已有的表结构建表后接入。镜像初始化变量只在空数据卷生效。当前 Compose 不会把 TaskHub 的 SQLite 数据自动迁进 MySQL，也不会消费 Redis。

### 配置独立 Windows Worker

在 Worker 仓库根目录的 `.env` 中写入实际的管理入口、设备编号及业务数据库连接。旧的设备仍需要保持独立的浏览器登录态。

```env
TASKHUB_BASE_URL=https://taskhub.example.internal
TASKHUB_TOKEN=填写与服务器一致的令牌
DEVICE_ID=worker-test-01

MYSQL_HOST=mysql.example.internal
MYSQL_DATABASE=taskhub_business
MYSQL_USER=taskhub_app
MYSQL_PASSWORD=填写业务账号密码
```

进入 Worker 仓库启动 `python -m scheduler`，在管理端设备列表检查心跳，并用隔离的测试任务确认领取、续租和结果回传。Worker 若使用飞书或平台账号，继续按根配置和平台配置设置。

## 3. 容器升级和远程运维边界

容器通过部署新镜像来升级。发布前停新单入口，等任务自然结束并暂停领取，再构建并重建 Server 与 Web。新容器健康后核对队列、设备和执行记录，再让 Worker 继续领取。发布流水线可以固定标签或镜像摘要，便于核对运行版本和回滚。回滚数据库时应先确认新版本是否已执行了不可逆迁移。

Windows 版「更新并重启」调用本机 Git、SSH 和计划任务。Linux 容器将此协调入口留空。当前 Server 镜像也未包含 MeshCentral 的 Node.js 和 CLI，Docker 部署默认只提供设备调度。需要一并启用远程桌面时，单独部署 MeshCentral 和 Agent，再构建带 Node.js、可信 CA 与对应版本 `meshctrl.js` 的 Server 镜像。对容器进程配置 `TASKHUB_MESH_URL`、容器内的 `TASKHUB_MESHCTRL_PATH` 和 Mesh 凭据。操作员浏览器也必须能访问用于签发的 MeshCentral HTTPS 地址。 [MeshCentral 部署说明](../README.md)

## 4. 生产目标为 MySQL 加 Redis 时的应用改造

**MySQL 作为持久数据源。** 将任务、租约、`run_id`、执行日志、设备、店铺、账号、权限及更新批次迁到 MySQL。单独给 TaskHub 建库和应用账号，业务库与调度库按各自权限管理。适配 SQL 占位符、SQLite 专有语法、JSON 和 UTC 时间字段，再用事务和行锁重建并发领取、续租、确认和上下游创建。同步检查定时晋级、取消和过期回收。

**Redis 用于跨进程传播。** 多个 Server 实例时可用 Pub/Sub 把任务变动转给各实例的 WebSocket，并用于减少 Worker 空队列轮询。浏览器重连后从 MySQL 补查当前列表。需要可重放时，再考虑 Streams 或 SQL outbox。租约和任务完成状态以 MySQL 提交为准，Redis 断开或重启时仍可恢复业务查询。定时维护任务应由单独协调器或数据库并发安全机制控制。

生产切换前，先在测试库迁移 SQLite 备份并对行数、任务状态、账号绑定、历史运行记录和时间字段。并发测试需要覆盖同一条任务只能被一台设备领取、重复 ACK 不创建重复下游、旧批次不能覆盖新批次、Redis 断开后任务仍可查询。正式切换时排空在跑任务，记录最后一个版本并保留可恢复备份。

[当前数据库初始化](../taskhub_server/app/db.py) · [调度事务](../taskhub_server/app/store.py) · [WebSocket 事件分发](../taskhub_server/app/events.py)
