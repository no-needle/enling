# 恩零双队列调度网关

Docker Compose 运行 FastAPI Server 和 Nginx 管理前端。Server 将任务、租约、权限和更新批次保存到 MySQL 调度库，Redis 负责广播和唤醒领单。Redis 断开后仍可通过数据库领单，恢复时管理端补查当前页。 [恩零生产部署与运维](../docs/TaskHub环境安装与部署.md#server)

Server 在中枢同一个 Docker 引擎里时可复用已有 `redis-net`。也可以使用远程 MySQL，在恩零的 Compose 项目中启动自己的 Redis。容器内运行 `python -m taskhub_server.check_redis` 可核对实际连接和订阅。

本地测试用独立 SQLite，开发网关可复用根 `.env` 中的 MySQL 和旧队列 Redis。 [开发与生产环境边界](../docs/TaskHub环境安装与部署.md#开发环境)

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

从独立旧网关 `https://hub.waai.space` 查询和复制渠道商品时，在 Server 部署配置中填写 `TASKHUB_LEGACY_BASE_URL` 和 `TASKHUB_LEGACY_TOKEN`。旧网关身份与当前 Worker 的网关身份分别配置。 [Docker 生产部署](../docs/TaskHub环境安装与部署.md#server)

## 本地运行后端

按[开发与隔离测试指南](../docs/TaskHub环境安装与部署.md#开发环境)启动，尤其注意鉴权配置需进入 Server 进程。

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

[启动与代理](../docs/TaskHub环境安装与部署.md#窗口二启动管理页面)

页面：登录 → 总览 / 应用 / 设备 / 店铺 / **任务**（WebSocket 实时状态）/ 渠道队列 / 运行日志 / **用户管理** / **角色权限**。菜单按 JWT 权限过滤；顶部仍可填网关 Token 作旁路。

总览页填写渠道和店铺，点击「取任务」即可批量导入该店铺的排队商品。导入接口 `POST /api/admin/product-tasks/import` 需要渠道队列和任务队列的写权限。缺少飞书记录 ID 的商品留在原队列。导入后由 Worker 从 `/dispatch/next` 领取，执行状态在「任务管理」查看。

## 可选的 MeshCentral 远程桌面

[生产配置与验收](../docs/TaskHub环境安装与部署.md#可选-meshcentral) · [原生联调](../docs/TaskHub环境安装与部署.md#原生-windows-联调)

在管理端「设备管理」填入 MeshCentral 节点 ID 后，拥有设备读取和管理权限的用户可打开远程桌面。Server 调用 MeshCtrl 签发目标设备的 5 分钟桌面分享链接。生产镜像内置远程桌面自动连接和快照脚本，MeshCentral 通过 `allowedFramingOrigins` 仅允许部署配置指定的恩零来源嵌入。跨站使用时核对会话 Cookie 的 SameSite 设置和浏览器的第三方 Cookie 策略。恩零心跳与 Mesh Agent 在线状态需分别检查。

## Worker 本地联调

在 Worker 仓库根目录运行以下命令。单任务模式会实际领取任务，请连接隔离测试网关。生产环境使用 `https://taskhub.waai.space` 和当前 Server 的网关令牌，常驻运行 `python -m scheduler`。

```bash
# 根 .env
# TASKHUB_BASE_URL=http://127.0.0.1:8088
# TASKHUB_TOKEN=（与隔离网关一致）
# DEVICE_ID=<唯一测试编号>

python -m scheduler --max-tasks 1 --once-empty-exit
```

`GET /dispatch/next` 的 `timeout` 控制空队列等待，支持 0 到 120 秒，默认 20 秒。Worker 通过 `--wait` 或 `SCHEDULER_WAIT_SECONDS` 配置该值。配置了设备更新密钥的 Worker 将等待上限缩短到 5 秒，以便及时处理维护指令。客户端 HTTP 超时为实际等待参数加 15 秒。生产两层 Nginx 的读取超时示例均为 180 秒，穿透也需要允许长轮询通过。HTTP 204 表示等待期间无可领任务。健康检查访问 `https://taskhub.waai.space/health`。 [恩零客户端](../common/taskhub/README.md)

## 单测

```bash
python -m pytest tests/test_taskhub_lease_and_ack.py tests/test_managed_update.py -q
```

## Windows 调度中心

企业账户在官网应用中心下载 Enling-Server-Setup.exe，核对 SHA-256 后按企业软件策略安装。当前为未签名 x64 版。安装器在当前用户的 LocalAppData 下创建 Enling/Server，数据库和配置独立存放于 Enling/ServerData。升级前停止服务，备份整个 ServerData 目录和外部数据库。程序目录与执行器独立。

1. 打开「恩零调度中心」，在本机浏览器创建 admin 密码，至少 12 位。保持控制台打开，按 Ctrl+C 停止。默认地址为 http://127.0.0.1:8088 。
2. 用管理员账号进入「服务器配置」。设备接入前设置自己的随机网关令牌（至少 32 位）与设备密钥映射（JSON 对象，设备编号映射至至少 24 位的密钥）。保存后退出并重开服务。请单独保管密钥，接口不会回显。
3. 局域网可改为指定 IPv4 或 0.0.0.0，防火墙只放行受信任网段。跨网络访问请配置 HTTPS 反向代理。生产环境建议使用独立 MySQL 和 Redis。切换数据库不会搬迁数据，首次连接新目标时按提示提供空库初始化密码，现有用户密码不变。
4. 管理员必须同时拥有用户和角色管理权限。界面保存值在下一次启动时优先于同名环境变量，一般字段清空可恢复外部配置，密钥留空保留原值。配置文件含明文密钥，只向服务运行账号开放。若错误配置导致无法启动，停止服务并恢复备份的 server.json。源码部署默认写 taskhub_server/data/server.json，Docker 使用持久卷 /var/lib/taskhub/server.json，可通过 ENLING_SERVER_CONFIG 指定其他路径。文件位置、可执行文件路径、重启任务等宿主机设置继续由部署者控制。

### 从源码构建

使用官方 Windows x64 CPython 3.14。先在 web/taskhub-admin 运行 npm ci 与 npm run build，然后回仓库根目录准备轮子和打包。构建机需 Pillow 生成图标，系统 .NET Framework 编译安装向导。FastAPI 和 Uvicorn 提供服务，websockets 支持实时通知，httpx 配合 TestClient 检查离线安装，python-multipart 处理表单数据。

```powershell
$base = 'C:\Python314'
& "$base\python.exe" -I -m pip download --only-binary=:all: -d .tmp/setup-wheels fastapi uvicorn websockets PyJWT redis pymysql httpx python-multipart requests Pillow cryptography python-dotenv
python -m scripts.build_server --python-home $base
```

构建过程自动执行两轮独立安装、登录、权限、配置保存及前端加载验证。成品位于 dist/setup/Enling-Server-Setup.exe。当前安装版使用前台进程，未注册系统服务，更新时手动覆盖安装。
