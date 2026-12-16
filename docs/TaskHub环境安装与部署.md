# TaskHub 环境安装与部署

只增加设备时直接看 [Worker](#worker)。生产上线看[第 4 节](#server)，开发和测试看[本地启动指南](开发与生产环境边界.md)。Worker 主动连接 Server，正常领单无需开放入站 SSH。第 2 节用于远程运维，第 3 节用于拉取代码，两种密钥分别管理。

## 1. 安装基础环境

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

## 2. 从本机免密连接远程设备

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

## 3. 在每台需要拉代码的机器配置 GitHub SSH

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

<a id="server"></a>

## 4. 部署生产 Server 和 Web

示例跟踪 `main`。已有生产环境使用 `master` 时沿用获批分支。每台机器的 `TASKHUB_UPDATE_BRANCH` 指向本机允许拉取的分支，Server 和各 Worker 可以分开升级。

从仓库根目录复制一次环境模板，再填写独立的生产配置。已有配置文件时保留它。

```powershell
Set-Location D:\waai_automation
$taskhubConfig = 'D:/TaskHubConfig/compose.env'
New-Item -ItemType Directory -Force -Path (Split-Path $taskhubConfig) | Out-Null
if (!(Test-Path -LiteralPath $taskhubConfig)) {
    Copy-Item 'deploy/docker/compose.env.example' $taskhubConfig
}
notepad.exe $taskhubConfig
```

1. 在上述文件填写[认证、调度库和旧网关](TaskHub-Docker部署.md#2-准备生产配置)。生产使用远程 MySQL、项目内 Redis 和 MeshCentral 时，准备 `redis.conf` 和[桌面服务配置](TaskHub-Docker部署.md#可选-meshcentral)。
2. 按[启动与验收](TaskHub-Docker部署.md#3-启动并验收生产栈)依次校验编排、初始化数据库、启动 Redis 和桌面服务、启动 Server 和 Web。已有部署沿用原项目名、配置文件和卷。
3. 配置公网转发，在执行机检查 `/health`，验证登录和渠道队列。生产容器不读取 Worker 根 `.env`。

<a id="worker"></a>

## 5. 安装并启动 Windows Worker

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
- **商品上架与回写**填写业务库 `MYSQL_HOST`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_DATABASE`。按需复制 [抖店](../doudian/.env.example)、[天猫](../tmall/.env.example)、[拼多多](../pdd/.env.example) 模板到同目录 `.env`。在店铺管理启用账号，检查登录设备限制。新机单独登录，不复制其他设备的会话。
- **浏览器和接码**默认 `CHROME_CDP=http://127.0.0.1:9222`，找不到 Chrome 时填 `CHROME_PATH`。按接码方式选配 `SMS_*`、`FNYUNHAO_*`、`JFBYM_TOKEN`。仅查飞书无需启动浏览器。
- **运维**需要桌面时[安装 Agent](#安装并绑定-mesh-agent)。自动更新需每台独立的 `TASKHUB_UPDATE_WORKER_KEY`，与 Server 的 `TASKHUB_UPDATE_WORKER_KEYS` 对应。本机配置发布分支、`TASKHUB_UPDATE_RESTART_TASK` 和[重启方式](TaskHub批次更新.md#接入-windows-worker)。不要分发管理员密码和 JWT 密钥。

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
- 切换「卡片」，确认已绑定设备能取得快照，每 30 秒发起新一轮；点击快照可进入操作会话。
- Edge 提示页面不可用时，先直接访问 MeshCentral 根地址确认测试证书，再核对 TaskHub 来源白名单。重新连接会签发新的短时会话。
