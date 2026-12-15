# TaskHub 多平台自动化

TaskHub 将飞书商品资料、设备调度和平台上架串成一条任务链。生产使用 Docker Compose 部署 Server 和管理端，独立 Windows Worker 执行浏览器任务。管理后台、Worker 和飞书工作流经外层 Nginx 和内网穿透访问同一个 HTTPS 入口。 [生产管理后台](https://taskhub.waai.space/)

开发 Server 复用根 `.env` 的 MySQL，可配置旧队列的 Redis 服务。自动化测试使用独立 SQLite。生产调度状态保存到 MySQL 专用库，Redis 负责实时通知和唤醒领单。

## 从哪里开始

- **从空机器开始安装**见 [TaskHub 环境安装与部署](docs/TaskHub环境安装与部署.md)，包含设备 SSH 免密、GitHub SSH、Server 和 Worker 的安装验收。

- **生产上线、数据服务、备份和恢复**见 [TaskHub 生产部署与运维](docs/TaskHub-Docker部署.md)。在 YFLMQ（`10.1.0.7`）的同一 Docker 引擎使用 `compose.existing-redis.yaml`，复用 `redis-net` 上的 `redis-copy`。远程 MySQL 搭配项目内 Redis 时使用 `compose.redis.yaml`。
- **生产域名与内网穿透**见 [Nginx 转发配置示例](deploy/nginx/taskhub.waai.space.conf.example)。公网 Nginx 转发到 Docker Web 入口，Web 再转发管理 API、Worker 请求和 WebSocket。
- **测试、开发和生产的配置**见 [开发与生产环境边界](docs/开发与生产环境边界.md)。
- **版本发布和设备维护**见 [批次更新](docs/TaskHub批次更新.md)。Docker Server 用宿主机代理重建镜像，Windows Worker 使用自己的计划任务。
- **设备接入**见 [虚拟内网与 Windows SSH 接入手册](docs/虚拟内网与Windows-SSH接入.md)。从管理台直接看桌面时，继续看本页 MeshCentral 章节。
- **运营建任务**见 [飞书工作流创建 TaskHub 任务](docs/飞书工作流创建TaskHub任务.md) 和 [任务节点与上下游协议](docs/任务节点与上下游协议.md)。
- **开发新任务**见 [RPA 脚本开发配置指南](docs/爬虫与RPA脚本开发配置指南.md) 和 [公共模块使用手册](docs/公共模块使用手册.md)。想先了解各模块职责，可读 [项目模块总览](docs/模块功能与使用手册.md)。
- **平台入口**可查 [抖店](doudian/docs/README.md)、[天猫](tmall/docs/PUBLISH.md)、[拼多多](pdd/docs/README.md)、[边界 BI](bianjie/docs/README.md) 和 [快手小店](kwaixiaodian/docs/README.md)。

## 仓库结构

- `deploy/docker/` 定义 Server、Web 镜像、MySQL/Redis 数据服务与宿主机更新代理。
- `deploy/nginx/` 提供生产域名与内网穿透的外层 Nginx 配置示例。
- `taskhub_server/` 提供队列、任务管理、设备、店铺、日志、权限和更新控制 API。
- `web/taskhub-admin/` 提供 Vue 管理页面，容器生产环境通过 Nginx 同源访问 API。
- `scheduler/` 是 Windows Worker 的常驻入口，负责设备心跳、领取、续租和回报。
- `apps/` 封装可调度的飞书准备与上架任务。各平台目录保存登录、素材和业务接口实现。
- `common/` 提供飞书、MySQL、浏览器、接码、日志和 TaskHub 客户端等公共能力。

## 同一设备并行准备和上架

在「应用管理 → 编辑 → 单设备并发上限」设置每台 Worker 可同时执行多少个同类任务。默认每个应用 1 个，飞书准备可以设置为 1–8。例如设为 2，一台设备可同时准备两件商品并上架另一件。每件商品依然要等自己的飞书准备成功才会生成上架任务。准备阶段查询飞书，素材压缩包仍在上架阶段下载。

抖店、天猫和拼多多在同一设备合计最多运行一个上架任务，避免抢占浏览器。普通任务合计最多 8 个，另预留一个上架名额。每个 Worker 最多同时监护 9 个任务，每台设备仅启动一个 Scheduler。调低上限只影响后续领取，取消任务只终止对应的子进程。

重启执行中的任务时，页面先显示「重启中」。设备确认旧进程停止后再入队。若原批次已成功则保留结果，未收到停止确认且租约超时则标记失败，请先核验平台结果再决定是否重跑。

先更新 Server 和 Web，再更新 Worker。旧版 Worker 仍然串行，新版 Worker 连接旧网关时也保持串行。首次升级已有 MySQL 库需要允许给 apps 表新增 max_concurrency 列。

## 开发机本地联调

本节用于开发和调试。生产启动及 MySQL、Redis 配置按[生产部署手册](docs/TaskHub-Docker部署.md)。

1. 在仓库根目录准备 Python 虚拟环境，用 `python -m pip install -r requirements.txt` 安装依赖。按[根配置模板](.env.example)填写本机 `.env`，再填实际使用平台的配置模板。真实的账号、Cookie、密钥和数据库文件留在运行设备。
2. 开发 Server 默认复用根 `.env` 的 `MYSQL_*`，可通过 `REDIS_URL` 接入旧队列 Redis。将 `TASKHUB_TOKEN`、`TASKHUB_JWT_SECRET` 和首次初始化所需的 `TASKHUB_ADMIN_PASSWORD` 设在 Server 启动进程中，再运行 `python -m taskhub_server --host 127.0.0.1 --port 8088`。
3. 在 `web/taskhub-admin/` 运行 `npm ci` 和 `npm run dev`。开发页面默认在 5173，代理到本地 8088。
4. 本机 Worker 的 `TASKHUB_BASE_URL` 指向 `http://127.0.0.1:8088`，配置唯一的 `DEVICE_ID` 和匹配令牌，再运行 `python -m scheduler`。

`python -m apps list` 可以查看已注册的任务。测试上架前按平台指南设置试跑模式，确认相应执行节点的实际参数。仓库的抖店和天猫上架示例可触发正式提交。

后端用 PyMySQL 读写调度库和 Worker 业务库，使用 redis-py 的异步 Pub/Sub 转发任务事件。运行单元测试时使用 `python -m pytest`，网关测试通过临时 SQLite 文件隔离数据。

## MeshCentral 远程桌面

生产部署将 `deploy/docker/compose.meshcentral.yaml` 加在所选 MySQL、Redis 编排之后。该编排启动独立的 MeshCentral 服务，并为 TaskHub Server 构建带 Node.js、可信 CA 和对应版本 MeshCtrl 的镜像。MeshCentral 使用独立 HTTPS 域名，每台参与远程桌面的 Windows Worker 安装对应的 Mesh Agent。 [生产 MeshCentral 部署、迁移与验收](docs/TaskHub-Docker部署.md#可选-meshcentral)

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
- 切换「卡片」，确认已绑定设备能取得快照，每 30 秒发起新一轮；点击快照可进入操作会话。
- Edge 提示页面不可用时，先直接访问 MeshCentral 根地址确认测试证书，再核对 TaskHub 来源白名单。重新连接会签发新的短时会话。

## 测试与历史资料

本地常用测试入口为 `python -m pytest -q`。数据库、设备和平台的正式验收分别按生产部署和业务指南执行，已有平台命令应先核对是否会写飞书、上传素材或保存商品。

仓库的 [开发约定](AGENTS.md) 涵盖公共模块修改、凭据和 Git 工作流；[风控说明](docs/风控说明.md) 用于理解现有业务调用的限制。`docs/superpowers/` 中的设计和实施计划，以及按日期保存的开发记录，按历史背景查阅。生产运行参数以[当前生产手册](docs/TaskHub-Docker部署.md)和仓库实际配置为准。
