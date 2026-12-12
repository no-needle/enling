# TaskHub 生产部署与运维

生产环境使用 Docker Compose 部署 TaskHub Server 和管理前端。**YFLMQ（`10.1.0.7`）同一 Docker 引擎**复用 `redis-net` 上的 `redis-copy`。**MySQL 在远程主机且 TaskHub 自管 Redis**时，单独启动项目内的 Redis。两种部署都由独立 Windows Worker 执行浏览器任务。以下命令从部署仓库根目录运行。

接口测试使用隔离的 SQLite 库。原生开发 Server 复用仓库根 `.env` 中的 MySQL 和旧队列 Redis。 [开发与生产环境边界](开发与生产环境边界.md)

生产管理后台、Windows Worker 和飞书工作流统一使用 `https://taskhub.waai.space/`。公网 Nginx 负责 TLS，经内网穿透转发到 YFLMQ 上的 Docker Web。运维节点访问 Worker 的 SSH 和 Worker 访问业务 MySQL 走各自的虚拟内网链路。 [虚拟内网与 Windows SSH 接入手册](虚拟内网与Windows-SSH接入.md)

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

- **应用入口。** `TASKHUB_HTTP_BIND` 和 `TASKHUB_HTTP_PORT` 对应 Docker 宿主机的 Web 发布地址。穿透客户端与 Docker 同机时，保留默认 `127.0.0.1:18088`。公网 Nginx 通过虚拟网直连时，将 Web 绑定到 YFLMQ 的实际虚拟 IP，并按实际来源收窄防火墙。宿主机更新代理也从这两个变量读取本机 Web 地址。
- **认证。** `TASKHUB_TOKEN` 与 Worker 一致。`TASKHUB_JWT_SECRET` 每次重建保持同一个值。`TASKHUB_ADMIN_USER` 和 `TASKHUB_ADMIN_PASSWORD` 用于初始化空库，已有账户由后台维护。容器默认关闭样例任务。
- **旧渠道。** 生产的「渠道队列」默认通过当前 Server 查询原网关 `https://hub.waai.space`。填写旧网关的 `TASKHUB_LEGACY_TOKEN`，或沿用 Compose 部署环境里影刀使用的 `GATEWAY_TOKEN`。两者均配置时优先使用 `TASKHUB_LEGACY_TOKEN`，由 Server 通过 `X-Auth-Token` 发送给旧网关。可用 `TASKHUB_LEGACY_BASE_URL` 指定其他可达入口。重建 Server 后请求 `/api/admin/product-tasks`，确认响应的 `source` 为 `legacy`。
- **MySQL 调度库。** 使用 `TASKHUB_DB_BACKEND=mysql` 和 `TASKHUB_MYSQL_*`。同一 Compose 的服务器地址填 `mysql`，端口 `3306`，库名默认 `taskhub`，账号默认 `taskhub_scheduler`。填入专用账号密码，并在 Server 首次启动前按下一节创建库和账号。外置实例填写容器可达的主机与端口。
- **MySQL 业务库。** 加载 `compose.mysql.yaml` 或 `compose.data.yaml` 时填 `MYSQL_ROOT_PASSWORD`、`MYSQL_DATABASE`、`MYSQL_USER` 和 `MYSQL_PASSWORD`。默认绑定 `127.0.0.1:3306`。确需跨机访问时，用 `MYSQL_BIND` 绑定宿主机内网地址，仅向授权的 Worker 开放 TCP 3306。Worker 的 `MYSQL_HOST` 填该内网地址或可解析域名。空 MySQL 卷会初始化业务库和账号，已有卷沿用原库和账号。短信、商品链接和规格等业务表按生产备份或业务表结构准备。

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

### 保留已有的全套数据服务编排

同一项目同时托管 MySQL 和 Redis 的环境继续使用基础编排和 [全套数据服务编排](../deploy/docker/compose.data.yaml)，沿用原项目名、`mysql_data` 与 `redis_data`。配置 `TASKHUB_MYSQL_HOST=mysql`、`redis:6379` 的连接地址和 `REDIS_CONFIG_PATH`。MySQL、Redis 都由平台通过容器可访问地址独立托管的现有环境，可继续只加载基础编排。

## 3. 启动并验收生产栈

以下以新环境项目名 `taskhub` 为例。已有环境沿用实际项目名。按部署模式选择一组 `overlays`，启动、验收和恢复都使用同一组文件。启用远程桌面时先按第 6 节准备 MeshCentral 配置，再将该附加文件放在文件列表末尾。先确认仓库干净、`HEAD` 对应发布提交，再执行 `config -q` 检查配置。预检通过后继续，`-q` 避免将解析出的连接凭据打印到终端。

```bash
export TASKHUB_BUILD_REVISION="$(git rev-parse HEAD)"
taskhub_project=taskhub
taskhub_config=/etc/taskhub/compose.env

# 选择一行。此处启用 YFLMQ 复用 Redis。
overlays=(compose.existing-redis.yaml)
# overlays=(compose.redis.yaml)                      # 远程 MySQL + 自管 Redis
# overlays=(compose.mysql.yaml compose.existing-redis.yaml)  # 项目内 MySQL + YFLMQ Redis
# overlays=(compose.data.yaml)                       # 项目内 MySQL 和 Redis
# overlays=()                                       # 独立托管 MySQL 和 Redis，只加载基础编排
# overlays+=(compose.meshcentral.yaml)              # 启用远程桌面时，取消此行注释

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

# 选择一行。此处启用 YFLMQ 复用 Redis。
$taskhubOverlays = @('compose.existing-redis.yaml')
# $taskhubOverlays = @('compose.redis.yaml')                       # 远程 MySQL + 自管 Redis
# $taskhubOverlays = @('compose.mysql.yaml', 'compose.existing-redis.yaml') # 项目内 MySQL + YFLMQ Redis
# $taskhubOverlays = @('compose.data.yaml')                        # 项目内 MySQL 和 Redis
# $taskhubOverlays = @()                                          # 独立托管 MySQL 和 Redis，只加载基础编排
# $taskhubOverlays += 'compose.meshcentral.yaml'                  # 启用远程桌面时，取消此行注释

$taskhubStack = @('--project-name', $taskhubProject, '--env-file', $taskhubConfig,
    '-f', 'deploy/docker/compose.yaml')
foreach ($file in $taskhubOverlays) { $taskhubStack += @('-f', "deploy/docker/$file") }
docker compose @taskhubStack config -q
```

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
- **经虚拟内网直连。** 公网 Nginx 所在主机已加入虚拟网且能访问 YFLMQ 时，可设 `proxy_pass http://10.1.0.7:18088`，同时将 `TASKHUB_HTTP_BIND` 设为 `10.1.0.7`，仅向反代的实际来源开放 Web 端口。先确认虚拟 IP 已就绪，再重新发布 `web`。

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

## 4. 接入独立 Windows Worker

在 Worker 安装 Python 依赖和 Chrome，在仓库根目录的 `.env` 中写入实际管理入口、设备编号及业务数据库连接。同时参考各平台 `.env.example` 填业务账号或表定位。浏览器会话和 Session 保存在各机器本机。

```env
TASKHUB_BASE_URL=https://taskhub.waai.space
TASKHUB_TOKEN=填写与服务器一致的令牌
DEVICE_ID=worker-test-01

MYSQL_HOST=mysql.example.internal
MYSQL_DATABASE=taskhub_business
MYSQL_USER=taskhub_app
MYSQL_PASSWORD=填写业务账号密码
```

进入 Worker 仓库启动 `python -m scheduler`。需要看到 Chrome 界面时，在执行任务的 Windows 用户交互会话中托管。先看管理端设备心跳，再选一个隔离的测试任务核对领取、续租和结果回传。管理设备和店铺账号时核对登录设备限制。飞书工作流的 HTTP 请求同样使用公网域名，并按任务接口填完整路径。 [RPA 配置指南](爬虫与RPA脚本开发配置指南.md) · [飞书工作流接入](飞书工作流创建TaskHub任务.md)

## 5. 用「更新并重启」升级 Docker Server

启用后，在「设备管理 → 更新并重启」发起批次。Server 先暂停新领取并等待在跑任务结束。宿主机代理通过 SSH 查出目标分支的提交，选中的 Windows Worker 在目标提交上完成预检、快进和重启。随后宿主机重建 **Server 和 Web 两个容器**，等到健康接口返回目标版本才上报完成。新 Server 从原 MySQL 调度库读取维护状态，重新核验选中 Worker 后开放领单。SQLite 首次切换须按第 7 节在维护窗口手工执行。

### 首次启用

1. **宿主机准备部署仓库。** 使用专用于部署的干净工作区，预先配置可免交互访问的 SSH `origin` 和 `known_hosts`。运行代理的用户须能访问这份仓库、配置文件与本机 Docker。代理留在宿主机，应用容器通过有限的轮询接口交接更新动作。
2. **设置更新密钥、目标分支和 Worker 密钥。** 在部署用的 Compose 环境文件填 `TASKHUB_UPDATE_DOCKER_KEY`（独立强随机密钥，至少 24 字符）、`TASKHUB_UPDATE_BRANCH`（默认 `main`）、`TASKHUB_UPDATE_WORKER_KEYS`（参加更新的各 Worker 的独立密钥 JSON）。每台 Windows Worker 仍要配匹配的 `TASKHUB_UPDATE_WORKER_KEY`、同一目标分支和本机重启计划任务。只更新 Docker Server 时可以不选 Worker。
3. **先手工部署一版带提交标识的镜像。** 初次启用代理或首次切换 Compose 附加文件前，完成正在进行的更新批次，安排独立维护窗口，暂停新投递和新领取并等待在跑任务结束。使用原项目名，在部署仓库所选的发布提交上执行第 3 节的预检、启动和验收。核对 `/health` 的发布提交和 Redis 检查结果，再按对应参数启动或重启宿主机代理。后续批次沿用这组附加文件和配置。

4. **启动宿主机代理。** 在宿主机用 Python 3.12 或更高版本运行代理，将仓库、环境文件、状态目录和项目名换成实际值。代理按目标提交的干净归档构建镜像，由宿主机服务管理器常驻。代理按 Compose 的 `TASKHUB_HTTP_BIND` 和 `TASKHUB_HTTP_PORT` 访问本机 Web（默认 `http://127.0.0.1:18088`），用于轮询并检查发布后的 `/health`。代理程序本身随宿主机运维版本更新。按第 3 节选择的附加文件设置参数。

   - YFLMQ 复用现有 Redis 使用 `--with-existing-redis`。
   - 远程 MySQL 和项目内 Redis 使用 `--with-redis`。
   - 项目内 MySQL 和 YFLMQ Redis 使用 `--with-mysql --with-existing-redis`。
   - 已有全套数据服务编排使用 `--with-data`。
   - 只加载基础编排时，保留示例到状态目录参数即可。
   - 启用 MeshCentral 时追加 `--with-meshcentral`，可与上述任一数据服务模式搭配。日常批次重建 `server web`，运行中的 MeshCentral 及其持久化数据继续使用。

以下命令以 YFLMQ 复用 Redis 并启用 MeshCentral 为例。按实际编排选择参数。

```bash
python3 deploy/docker/update_host.py --repo /opt/TaskHubDeploy --env-file "$taskhub_config" \
  --project-name "$taskhub_project" --state-dir /var/lib/taskhub/update --with-existing-redis --with-meshcentral
```

```powershell
python deploy/docker/update_host.py --repo D:/TaskHubDeploy --env-file $taskhubConfig `
    --project-name $taskhubProject --state-dir D:/TaskHubData/update --with-existing-redis --with-meshcentral
```

5. **检查设备页。** 弹窗应显示 Docker 模式、Server 镜像版本和宿主机代理在线状态。Docker Server 的路径由宿主机参数管理，网页只需要填写选中 Worker 的代码目录和计划任务。代理离线或者镜像缺提交标识时，Server 拒绝开启更新批次。

### 失败后怎么处理

- **宿主机预检失败。** 先看后台给出的错误阶段，再查代理本机日志、仓库状态、SSH、远端分支及 Compose 项目名。修复后可重试。Worker 尚未更新时也可以结束维护。
- **Worker 更新失败。** 先查设备在线、重启任务和实际运行版本，一直保留暂停领单，修复后按弹窗重试。仍需要 Worker 达到目标提交，才会重建 Server。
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
- **经 VNT 直连。** 公网 Nginx 能经 VNT 访问 YFLMQ 时，将 `TASKHUB_MESH_BIND` 改为该主机的虚拟 IP（如 `10.1.0.7`），将 Nginx 的上游改为 `http://10.1.0.7:18443`。仅允许反代的实际来源访问该 HTTP 端口，按容器内看到的来源配置 `tlsOffload`。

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

从 MeshCentral 的目标设备组下载 Windows Agent 安装包。容器首次启动可能从 GitHub 下载 Agent 文件，出口受限时提前按官方镜像说明准备对应版本的文件。安装后在 MeshCentral 确认节点在线，把该节点 ID 写入 TaskHub「设备管理 → 编辑 → 远程节点」。已有 Agent 先核对管理地址和分组。 [Windows Agent 安装与绑定](../README.md#安装并绑定-mesh-agent) · [MeshCentral Docker 说明](https://github.com/Ylianst/MeshCentral/tree/1.3.2/docker)

#### 验收远程桌面

1. 用浏览器访问 MeshCentral 的 HTTPS 根地址，确认域名、证书链和登录页。再从 Server 容器通过 Node 检查同一实际地址，HTTP 应返回 `200`。命令使用环境里的域名，输出状态码即可。

   ```bash
   docker compose "${stack[@]}" exec -T server node -e 'fetch(process.env.TASKHUB_MESH_URL).then(r => { console.log(r.status); if (!r.ok) process.exitCode = 1; }).catch(e => { console.error(e.cause?.code ?? e.message); process.exitCode = 1; })'
   ```

   ```powershell
   docker compose @taskhubStack exec -T server node -e 'fetch(process.env.TASKHUB_MESH_URL).then(r => { console.log(r.status); if (!r.ok) process.exitCode = 1; }).catch(e => { console.error(e.cause?.code ?? e.message); process.exitCode = 1; })'
   ```

2. 从一台 Windows Worker 确认实际 MeshCentral 域名可解析、443 可访问，Mesh Agent 服务在运行，节点在正确设备组内上线。另在 TaskHub 核对 Scheduler 心跳。
3. 用具备设备读取和管理权限的 TaskHub 账号，验证已绑定测试设备的「远程连接」能在设备页内自动连接，键鼠和全屏可用。浏览器网络面板应显示相应桌面 WebSocket 握手返回 `101`，卡片快照可取得并约每 30 秒刷新。另用缺少对应权限的账号确认服务端拒绝签发。排查时只记录状态码，分享链接包含临时凭据。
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
