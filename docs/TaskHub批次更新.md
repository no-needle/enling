# TaskHub 批次更新

生产环境由 Docker Compose 运行 Server 和管理前端，宿主机代理负责重建镜像。Windows Worker 各自更新、重启和恢复领单，允许不同设备运行不同版本。首次部署、代理配置和镜像恢复按 [TaskHub 生产部署与运维](TaskHub-Docker部署.md#5-用更新并重启升级-docker-server) 执行。

更新时，Docker 宿主机代理和参与更新的 Worker 分别使用其运行账号通过 SSH 拉取各自的 Git `origin`。远程登录 Worker 使用入站 SSH，对应公钥单独配置。 [虚拟内网与 Windows SSH 接入手册](虚拟内网与Windows-SSH接入.md)

## 对齐 Docker 宿主机代理与生产编排

沿用生产项目名和仓库外配置。远程 MySQL、项目内 Redis 和 MeshCentral 对应 `--with-redis --with-meshcentral`。其他组合和命令统一见[宿主机代理配置](TaskHub-Docker部署.md#首次启用)。变更 Web 绑定地址后重启代理，分别检查本机和公网健康状态。

首次切换附加文件时，先结束正在进行的批次，再在独立维护窗口手工部署并验收。用部署所选的 Compose 文件执行 `config -q`、检查 `/health` 的 `revision`，并在 Server 容器运行 `python -m taskhub_server.check_redis` 验证实际 Redis 连接与订阅。启用 MeshCentral 时，先用当前发布提交启动并初始化 MeshCentral，再验证一台测试 Agent 的远程桌面。确认通过后，用同一组附加文件对应的参数启动或重启代理，再发起新的批次。恢复包包含应用镜像标记、原编排及其 `extends` 依赖，恢复时沿用原项目名、环境文件和附加文件列表。 [启动和验收命令](TaskHub-Docker部署.md#3-启动并验收生产栈) · [应用回滚命令](TaskHub-Docker部署.md#失败后怎么处理)

## Server 定时更新

在设备管理的「更新并重启」窗口启用「Server 定时更新」，选择每天的北京时间并保存。Windows Server 还需填写本机仓库目录。Docker Server 使用宿主机代理现有的仓库与 Compose 配置。

Server 在所选时刻的一分钟内最多发起一次更新。已有 Server 维护或 Docker 代理未就绪时，当天错过的计划不会补跑。单独更新 Worker 不影响定时计划。定时批次沿用暂停领单、排空和重启后的镜像核验。发布分支已经是运行版本时，检查结束后恢复领单。关闭定时开关只影响后续触发。

## 接入 Windows Worker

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

## 发起批次

使用具有 `user:admin` 和 `role:admin` 权限的管理端账号登录，打开「设备管理 → 更新并重启」。选择 Worker 后，为每台设备填写 Scheduler 实际使用的仓库根目录。Docker 宿主机工作区须干净，Worker 本地无冲突的改动可保留。Git 快进会覆盖 Worker 本地文件时，更新停止并报告该设备。

选择「更新 Worker」时，可以选一台、多台或全选可用设备，随时追加其他设备。选中设备立即暂停领取新任务，各自等待本机全部并发任务结束后再预检，空闲的设备可以同时更新。每台设备根据自己的分支预检并安装，重启后由新进程回连确认。目标提交和运行版本供排查使用，版本不同不会触发失败。若 Server 正在维护，设备仍需等全局暂停解除才能领单。

选择「更新 Server」时，两个本地队列暂停新领取，等待运行中的任务结束。Docker 宿主机重建 Server 和 Web 后，新 Server 连接同一个专用 MySQL 调度库，核验运行版本后恢复领单。每个调度库运行一个活动 Server。Worker 的 MySQL 业务库独立运行，Redis Pub/Sub 在 Server 重连后继续转发任务事件。

启用 MeshCentral 的环境仍由批次重建 `server web`，原 MeshCentral 容器继续运行。应用回滚沿用原 MeshCentral 附加文件和环境配置，恢复包用于重建 `server web`。MeshCentral 服务升级和数据恢复在独立维护窗口进行。 [MeshCentral 备份和恢复](TaskHub-Docker部署.md#迁移备份与恢复-meshcentral)

## 原生 Windows Server 兼容

已有原生 Windows Server 可沿用本地更新方式。为 Server 进程配置它自己的 `TASKHUB_UPDATE_RESTART_TASK`、SSH `origin`、发布分支和 Worker 密钥表，弹窗里只填 Server 仓库根目录。Server 重启后应连接原调度库。原生开发默认读取根 `.env` 的 `MYSQL_*`，可用 `REDIS_URL` 复用旧队列的 Redis。仍在使用已有 SQLite 文件的实例应保留显式的 `TASKHUB_DB_BACKEND=sqlite` 和原 `TASKHUB_DB_PATH`。切换到 MySQL 时需要显式迁移旧库。原生部署如有前端构建或依赖安装，由本机受控重启脚本处理。

## 更新失败后能否领单

- **等待或检查中**可在设备行取消。预检失败且确认未下发安装时，设备自动恢复领单。等待业务任务执行结束的时间不计入更新超时。
- **安装或重启中**等待设备回报，空闲后等待上线和开始预检后的更新各有 10 分钟超时。收到安装指令后失败的设备暂停领单。检查计划任务和进程状态，点击「重试」会重新读取本机分支。确认设备可安全领单后也可点「结束更新」解除暂停。此操作无法撤回已发指令或回滚代码。
- **旧版提示运行版本与目标不一致**时，已经重启的 Worker 再次连接后会自动消除该误报。其他故障需要单独处理。某台机器失败不影响继续选择其他设备。
- Server 排空时，有效租约继续等待。出现失效租约会中止本轮更新并恢复领单，相关任务标为失败。先核对设备、任务 ID、平台商品和飞书，再决定是否重跑。

## 测试要点

1. 让两台测试 Worker 各领一条任务，同时保留排队和计划任务。启动 Server 更新，确认两个队列停止分发，旧任务能续租、回报并自然结束。
2. 分别模拟宿主机代理离线、Docker 工作区有改动、Worker 离线、本地文件冲突、分支无法快进、SSH 失败和重启权限不足。验证某台 Worker 失败后可结束或重试，也可直接选择其他设备。新尝试不受旧回报影响。
3. 让两台 Worker 使用不同提交，一台更新时发起 Server 更新。确认只在新进程回连后解除对应设备的暂停，Server 部署无需等待 Worker 版本对齐。从部署宿主机访问 Web 的本机 `/health`，再从 Worker 网络访问 `https://taskhub.waai.space/health`，两次应返回本次 Server 构建的 `revision`。
4. 使用网关口令尝试启动更新，应该返回拒绝。用其他设备的更新密钥轮询也应失败。核对网页代码目录与本机目录一致，重启任务取自本机配置。
5. 启用 MeshCentral 的测试环境在批次前后核对 `meshcentral` 容器 ID 和持久化挂载，例如用生产编排执行 `docker compose ps -q meshcentral`。通过更新后的管理端连接一台已绑定的测试 Agent，再用生成的恢复包演练应用回滚并复查远程桌面。
