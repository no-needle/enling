# TaskHub 批次更新

生产环境由 Docker Compose 运行 Server 和管理前端，由宿主机代理重建镜像，独立的 Windows Worker 通过本机计划任务重启。首次部署、代理配置和镜像恢复按 [TaskHub 生产部署与运维](TaskHub-Docker部署.md#5-用更新并重启升级-docker-server) 执行。

更新时，Docker 宿主机代理和参与更新的 Worker 分别使用其运行账号通过 SSH 拉取各自的 Git `origin`。远程登录 Worker 使用入站 SSH，对应公钥单独配置。 [虚拟内网与 Windows SSH 接入手册](虚拟内网与Windows-SSH接入.md)

## 对齐 Docker 宿主机代理与生产编排

保留应用正在使用的项目名和仓库外环境文件。宿主机代理从 `TASKHUB_HTTP_BIND` 和 `TASKHUB_HTTP_PORT` 读取 Docker Web 的本机地址，默认访问 `http://127.0.0.1:18088` 轮询更新指令并校验发布后的 `/health`。变更 Web 发布地址或端口后，按新配置重启代理并重新验收本机与公网入口。公网 Nginx 按穿透实际端点回源，Worker 及管理后台通过 `https://taskhub.waai.space/` 访问。按当前生产编排选择宿主机代理参数。 [公网入口配置](TaskHub-Docker部署.md#配置公网-nginx-与内网穿透)

- YFLMQ（`10.1.0.7`）同一 Docker 引擎复用 `redis-copy` 和 `redis-net` 时，加载 `compose.existing-redis.yaml`，代理用 `--with-existing-redis`。项目内 MySQL 与 YFLMQ Redis 搭配时，再加载 `compose.mysql.yaml`，代理用 `--with-mysql --with-existing-redis`。
- 远程 MySQL 配项目内 Redis 时，加载 `compose.redis.yaml`，代理用 `--with-redis`。
- MySQL 和 Redis 都由同一项目管理的全套编排加载 `compose.data.yaml`，代理用 `--with-data`。
- MySQL 和 Redis 均独立托管且应用仅加载 `compose.yaml` 时，代理使用基础参数。
- 已启用 MeshCentral 时，在所选数据服务参数后追加 `--with-meshcentral`。例如 YFLMQ 复用现有 Redis 的代理参数使用 `--with-existing-redis --with-meshcentral`。代理会最后加载 `compose.meshcentral.yaml`，按现网编排构建包含 MeshCtrl 的 Server 镜像。 [MeshCentral 生产部署](TaskHub-Docker部署.md#可选-meshcentral)

首次切换附加文件时，先结束正在进行的批次，再在独立维护窗口手工部署并验收。用部署所选的 Compose 文件执行 `config -q`、检查 `/health` 的 `revision`，并在 Server 容器运行 `python -m taskhub_server.check_redis` 验证实际 Redis 连接与订阅。启用 MeshCentral 时，先用当前发布提交启动并初始化 MeshCentral，再验证一台测试 Agent 的远程桌面。确认通过后，用同一组附加文件对应的参数启动或重启代理，再发起新的批次。恢复包包含应用镜像标记、原编排及其 `extends` 依赖，恢复时沿用原项目名、环境文件和附加文件列表。 [启动和验收命令](TaskHub-Docker部署.md#3-启动并验收生产栈) · [应用回滚命令](TaskHub-Docker部署.md#失败后怎么处理)

## Server 定时更新

在设备管理的「更新并重启」窗口启用「Server 定时更新」，选择每天的北京时间并保存。Windows Server 还需填写本机仓库目录。Docker Server 使用宿主机代理现有的仓库与 Compose 配置。

Server 在所选时刻的一分钟内最多发起一次更新。已有更新批次或 Docker 代理未就绪时，当天错过的计划不会补跑。定时批次沿用暂停领单、排空和重启后的版本核验。发布分支已经是运行版本时，检查结束后恢复领单。关闭定时开关只影响后续触发。

## 接入 Windows Worker

1. 在 Worker 上用运行 Scheduler 的账号验收 Git SSH。`origin` 使用 SSH 地址，该账号的私钥和已核验的 `known_hosts` 保存在本机。检查配置的发布分支可免交互访问。
2. 在 Windows 任务计划程序中注册可按需运行的重启任务，给实际运行 Scheduler 的账号查询和运行权限。计划任务启动独立进程，用固定脚本重启本机 Worker。需要操作 Chrome 时，在实际操作桌面的 Windows 用户会话中启动 Worker。现有 NSSM 托管可以沿用重启服务的脚本。
3. 在 Worker 进程环境中设置 `TASKHUB_UPDATE_RESTART_TASK`，填写注册的任务名及其路径（如 `\TaskHub\RestartWorker`）。`TASKHUB_UPDATE_BRANCH` 与宿主机代理一致，默认 `main`。设置 `TASKHUB_UPDATE_WORKER_KEY` 为该设备专用的随机密钥，至少 24 字符。
4. 在 Server 的 Compose 环境文件中设置 `TASKHUB_UPDATE_WORKER_KEYS`，内容为设备 ID 到对应更新密钥的 JSON 对象。按总手册重新加载 Server 容器配置，再重启已运行的 Worker 以读取配置。Worker 以 `TASKHUB_BASE_URL=https://taskhub.waai.space` 访问更新接口，真实密钥只保存在部署机器。

可在 Worker 代码目录中使用实际运行账号检查分支和计划任务，将示例分支与任务名替换为本机配置。

```powershell
git -c 'core.sshCommand=ssh -o BatchMode=yes -o ConnectTimeout=10' ls-remote --exit-code origin refs/heads/main
schtasks.exe /Query /TN '\TaskHub\RestartWorker'
```

在测试窗口执行一次计划任务，确认它能重启 Worker。新版本运行需要安装依赖时，把相应步骤放到本机受控重启脚本中。

## 发起批次

使用具有 `user:admin` 和 `role:admin` 权限的管理端账号登录，在「设备管理 → 更新并重启」确认 Docker 宿主机代理在线且显示当前镜像的 Git 版本。选择 Worker 后，为每台设备填写 Scheduler 实际使用的仓库根目录和计划任务名称。弹窗可复用上一批配置，也可仅更新 Docker Server。Docker 宿主机工作区须干净，Worker 本地无冲突的改动可保留。Git 快进会覆盖 Worker 本地文件时，更新停止并报告该设备。

选择「更新 Worker」时，可以选一台、多台或全选已启用设备。选中设备立即暂停领取新任务，各自等待本机全部并发任务结束后再预检，多台可以同时更新。重启后的运行版本核验通过就恢复领单。首次使用前，Worker 需要先升级 Scheduler。后台填写代码目录，重启计划任务由 Windows 本机进程的 `TASKHUB_UPDATE_RESTART_TASK` 指定。

选择「更新 Server」时，两个本地队列暂停新领取，等待运行中的任务结束。Docker 宿主机重建 Server 和 Web 后，新 Server 连接同一个专用 MySQL 调度库，核验运行版本后恢复领单。每个调度库运行一个活动 Server。Worker 的 MySQL 业务库独立运行，Redis Pub/Sub 在 Server 重连后继续转发任务事件。

启用 MeshCentral 的环境仍由批次重建 `server web`，原 MeshCentral 容器继续运行。应用回滚沿用原 MeshCentral 附加文件和环境配置，恢复包用于重建 `server web`。MeshCentral 服务升级和数据恢复在独立维护窗口进行。 [MeshCentral 备份和恢复](TaskHub-Docker部署.md#迁移备份与恢复-meshcentral)

## 原生 Windows Server 兼容

已有原生 Windows Server 可沿用本地更新方式。为 Server 进程配置它自己的 `TASKHUB_UPDATE_RESTART_TASK`、SSH `origin`、发布分支和 Worker 密钥表，在弹窗额外填写 Server 仓库根目录与重启任务。Server 重启后应连接原调度库。原生开发默认读取根 `.env` 的 `MYSQL_*`，可用 `REDIS_URL` 复用旧队列的 Redis。仍在使用已有 SQLite 文件的实例应保留显式的 `TASKHUB_DB_BACKEND=sqlite` 和原 `TASKHUB_DB_PATH`。切换到 MySQL 时需要显式迁移旧库。原生部署如有前端构建或依赖安装，由本机受控重启脚本处理。

## 测试要点

1. 让两台测试 Worker 各领一条任务，同时保留排队和计划任务。启动更新，确认两个队列停止分发，旧任务能续租、回报并自然结束。
2. 分别模拟宿主机代理离线、Docker 工作区有改动、Worker 离线、本地文件冲突、分支无法快进、SSH 失败和重启权限不足。确认页面能看到故障阶段及相关设备。验证 Worker 上无冲突的本地改动和未跟踪文件会保留。预检阶段可以结束维护，开始更新后须完成版本核验才能恢复领单。
3. 准备一个测试提交，确认全部选中的 Worker 先重启并报告目标版本，再重建 Server 和 Web。从部署宿主机访问 Web 的本机 `/health`，再从 Worker 网络访问 `https://taskhub.waai.space/health`，两次应返回目标 `revision`。Server 恢复后批次状态仍可见，选中的 Worker 再次报告版本后即可恢复领单。
4. 使用网关口令尝试启动更新，应该返回拒绝。用其他设备的更新密钥轮询也应失败。修改网页目录或任务名称时，应被本机校验拒绝。
5. 启用 MeshCentral 的测试环境在批次前后核对 `meshcentral` 容器 ID 和持久化挂载，例如用生产编排执行 `docker compose ps -q meshcentral`。通过更新后的管理端连接一台已绑定的测试 Agent，再用生成的恢复包演练应用回滚并复查远程桌面。
