# TaskHub 双队列调度网关

Docker Compose 运行 FastAPI Server 和 Nginx 管理前端。Server 将任务、租约、权限和更新批次保存到 MySQL 调度库，Redis 负责广播和唤醒领单。Redis 断开后仍可通过数据库领单，恢复时管理端补查当前页。 [TaskHub 生产部署与运维](../docs/TaskHub-Docker部署.md)

Server 在中枢同一个 Docker 引擎里时可复用已有 `redis-net`。也可以使用远程 MySQL，在 TaskHub 的 Compose 项目中启动自己的 Redis。容器内运行 `python -m taskhub_server.check_redis` 可核对实际连接和订阅。

本地测试用独立 SQLite，开发网关可复用根 `.env` 中的 MySQL 和旧队列 Redis。 [开发与生产环境边界](../docs/开发与生产环境边界.md)

队列和管理接口如下。

| 队列 | 路径 | 谁用 |
|------|------|------|
| 渠道队列（兼容） | `/tasks/*`、`/task-statuses`、`/task-status` | 旧 channel+shop 商品单；`take_task` / `mode=loop` |
| 任务队列（多脚本） | `/dispatch/next`、`/dispatch/renew`、`/dispatch/ack` | `python -m scheduler` |

| 功能 | 路径 | 谁用 |
|------|------|------|
| 管理 | `/api/admin/*` | Vue 管理页和飞书工作流（JWT 或网关令牌） |
| 登录 / IAM | `/api/auth/*`、`/api/admin/iam/*` | JWT 登录、用户/角色权限配置 |
| 实时推送 | `WS /api/ws?token=` | 任务状态变更 |

创建抖店任务时可选「先准备飞书参数，成功后生成上架任务」。店铺、账号、设备、执行时间和任务参数作为下游生成配置保存到上游。上游先单独入队，查询成功后创建下游。复制现网渠道任务时默认启用准备；限流和临时故障会退避重试，准备失败时可修正上游的 `source.record_id` 再重启。

先在管理页 **应用** 登记可调度脚本（`job_name` / 默认参数 / env_packages），创建任务时**必须选择已启用应用**。  
还可指定：定时计划（立即 / 定点一次 / cron）、优先级、是否指定设备、payload 任务参数。

生产入口为 `https://taskhub.waai.space/`。公网 Nginx 经内网穿透连到 Docker Web，由 Web 同源提供管理页并转发 API。`common.taskhub` 客户端通过 `TASKHUB_BASE_URL` 选择目标网关，生产 Worker 填 `https://taskhub.waai.space`，同机联调填 `http://127.0.0.1:8088`。飞书工作流向 `https://taskhub.waai.space/api/admin/dispatch-tasks` 提交任务。 [公网 Nginx 配置](../deploy/nginx/taskhub.waai.space.conf.example) · [飞书工作流配置](../docs/飞书工作流创建TaskHub任务.md)

从独立旧网关 `https://hub.waai.space` 查询和复制渠道商品时，在 Server 部署配置中填写 `TASKHUB_LEGACY_BASE_URL` 和 `TASKHUB_LEGACY_TOKEN`。旧网关身份与当前 Worker 的网关身份分别配置。 [Docker 生产部署](../docs/TaskHub-Docker部署.md)

## 本地运行后端

以下命令在仓库根目录执行。需要打开已有 SQLite 的原生环境可显式设置 `TASKHUB_DB_BACKEND=sqlite` 并沿用原来的 `TASKHUB_DB_PATH`。

```bash
pip install -r requirements.txt
python -m taskhub_server
# 默认 http://127.0.0.1:8088
# 可选：--port 8088 --reload
```

后端进程读取以下环境变量。生产编排传入的配置以总手册为准。

| 变量 | 说明 |
|------|------|
| `TASKHUB_TOKEN` / `GATEWAY_TOKEN` | Worker / 网关旁路口令；管理端也可带 `X-Auth-Token` 超管旁路；空则开发态不鉴权 |
| `TASKHUB_JWT_SECRET` | 管理端 JWT 密钥（生产必改） |
| `TASKHUB_JWT_EXPIRE_SEC` | JWT 有效期秒，默认 7 天 |
| `TASKHUB_ADMIN_USER` / `TASKHUB_ADMIN_PASSWORD` | 首次空库默认管理员，默认 `admin` / `admin123` |
| `TASKHUB_DB_BACKEND` | `mysql` 或 `sqlite`。原生启动配置了 MySQL 地址时自动选择 MySQL，测试会显式注入 SQLite 路径 |
| `TASKHUB_MYSQL_*` | 覆盖各项 `MYSQL_*` 连接配置，生产设置专用调度库和账号 |
| `TASKHUB_DB_PATH` | SQLite 路径，本地默认 `taskhub_server/data/hub.db`，Compose 中为 `/var/lib/taskhub/hub.db` |
| `TASKHUB_REDIS_URL` / `REDIS_URL` | 已有 Redis 的连接地址；都为空时也可用 `REDIS_HOST` 与端口、认证等拆分配置 |
| `TASKHUB_REDIS_CHANNEL` | Pub/Sub 通道名，默认 `taskhub:events:v1`，共用 Redis 时为各部署设置不同值 |
| `TASKHUB_SEED` | 空 SQLite 库默认生成示例任务，空 MySQL 库默认关闭；`0` 显式关闭 |
| `TASKHUB_LEGACY_BASE_URL` / `TASKHUB_LEGACY_TOKEN` | Server 查询和复制独立旧网关任务时使用 |
| `TASKHUB_HOST` / `TASKHUB_PORT` | 监听地址 |
| `TASKHUB_LEASE_SECONDS` | 领取租约秒数（默认 600）；超时未 ack 回收为「排队中」 |
| `TASKHUB_MAX_RUN_SECONDS` | 单次执行最长占用（默认至少 7200，且 ≥ 6×租约）；超时拒绝续租并强制回收，避免挂死占设备 |
| `TASKHUB_HEARTBEAT_TIMEOUT_SEC` | 设备/RPA 心跳超时（默认 90）视为离线 |
| `SCHEDULER_HEARTBEAT_SECONDS` | Worker 上报间隔（默认 30） |

### 鉴权与权限

- **Worker**：仍用 `X-Auth-Token`（与 `TASKHUB_TOKEN` 一致）。
- **管理端**：优先 `Authorization: Bearer <jwt>`（`POST /api/auth/login`）；也可用网关 Token 旁路。
- **无自助注册**：`/api/auth/register` 固定 403；账号只能由具备 `user:admin` 的管理员在「用户管理」添加。
- **RBAC**：预置角色 `admin`（含用户/角色管理）/ `operator`（业务操作，不开户）/ `viewer`（只读）。在「角色权限」勾选权限码；「用户管理」把角色赋给用户。接口按权限码拒绝 403。

### WebSocket

生产任务页连接 `wss://taskhub.waai.space/api/ws?token=<JWT或网关令牌>`。公网 Nginx 和 Docker Web 保留 WebSocket Upgrade。服务端在创建、暂停、领取和确认等变更时推送任务事件。代理与排查日志避免记录含令牌的查询串。

SQLite 写事务使用 `BEGIN IMMEDIATE`，MySQL 写事务锁定调度库中的专用行。领取由事务和状态条件保证单消费者，ack 对终态幂等。每个 MySQL 调度库由一个活动 Server 管理，后台回收过期租约并晋级到期计划。

心跳：`POST /api/heartbeat/device`（设备在线）+ `POST /api/heartbeat/rpa`（RPA 服务）；`python -m scheduler` 会双报。管理端「设备」页展示在线状态。

## 本地运行前端

```bash
cd web/taskhub-admin
npm ci
npm run dev
# http://127.0.0.1:5173 ，Vite 代理到 8088
```

页面：登录 → 总览 / 应用 / 设备 / 店铺 / **任务**（WebSocket 实时状态）/ 渠道队列 / 运行日志 / **用户管理** / **角色权限**。菜单按 JWT 权限过滤；顶部仍可填网关 Token 作旁路。

总览页填写渠道和店铺，点击「取任务」即可批量导入该店铺的排队商品。导入接口 `POST /api/admin/product-tasks/import` 需要渠道队列和任务队列的写权限。缺少飞书记录 ID 的商品留在原队列。导入后由 Worker 从 `/dispatch/next` 领取，执行状态在「任务管理」查看。

## 可选的 MeshCentral 远程桌面

生产在选定的 MySQL、Redis 编排后加载 `compose.meshcentral.yaml`。该文件启动 MeshCentral，并为 `server` 选择包含 Node.js、可信 CA 和同版本 MeshCtrl 的镜像。镜像内 CLI 路径由编排自动注入，签发会话时会校验证书链与主机名。另在 Windows Worker 安装对应的 Mesh Agent。 [生产 MeshCentral 部署与验收](../docs/TaskHub-Docker部署.md#可选-meshcentral) · [原生联调与 Agent 接入](../README.md#meshcentral-远程桌面)

Server 使用 `TASKHUB_MESH_URL` 指向操作员浏览器、Server 容器和 Agent 均可访问的独立 HTTPS 根地址。`MESHCTRL_LOGINUSER` 与 `MESHCTRL_LOGINPASS` 填写有目标设备组桌面分享权限的专用账号凭据，也可分别填写 MeshCentral 生成的 API 登录令牌用户名和密码。`MESHCTRL_TOKEN` 的含义是登入时的二次验证代码。原生 Server 还需设置 `TASKHUB_MESHCTRL_PATH`，私有联调 CA 可通过 `NODE_EXTRA_CA_CERTS` 提供给 Node。

在管理端「设备管理」填入 MeshCentral 节点 ID 后，拥有设备读取和管理权限的用户可打开远程桌面。Server 调用 MeshCtrl 签发目标设备的 5 分钟桌面分享链接。生产镜像内置远程桌面自动连接和快照脚本，MeshCentral 通过 `allowedFramingOrigins` 仅允许部署配置指定的 TaskHub 来源嵌入。跨站使用时核对会话 Cookie 的 SameSite 设置和浏览器的第三方 Cookie 策略。TaskHub 心跳与 Mesh Agent 在线状态需分别检查。

## Worker 本地联调

在 Worker 仓库根目录运行以下命令。单任务模式会实际领取任务，请连接隔离测试网关。生产环境使用 `https://taskhub.waai.space` 和当前 Server 的网关令牌，常驻运行 `python -m scheduler`。

```bash
# 根 .env
# TASKHUB_BASE_URL=http://127.0.0.1:8088
# TASKHUB_TOKEN=（与网关一致，或都留空）
# DEVICE_ID=waai004

python -m scheduler --max-tasks 1 --once-empty-exit
```

`GET /dispatch/next` 的 `timeout` 控制空队列等待，支持 0 到 120 秒，默认 20 秒。Worker 通过 `--wait` 或 `SCHEDULER_WAIT_SECONDS` 配置该值。配置了设备更新密钥的 Worker 将等待上限缩短到 5 秒，以便及时处理维护指令。客户端 HTTP 超时为实际等待参数加 15 秒。生产两层 Nginx 的读取超时示例均为 180 秒，穿透也需要允许长轮询通过。HTTP 204 表示等待期间无可领任务。健康检查访问 `https://taskhub.waai.space/health`。 [TaskHub 客户端](../common/taskhub/README.md)

## 单测

```bash
python -m pytest tests/test_taskhub_lease_and_ack.py tests/test_managed_update.py -q
```
