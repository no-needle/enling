# TaskHub 环境安装与部署

按顺序完成组网、设备 SSH、GitHub SSH、Server、Worker，最后验收。示例使用中枢 `10.1.0.4`、生产 Docker 宿主机 `10.1.0.7` 和 Worker `10.1.0.25`，替换为现场实际地址与账号。

## 1. 安装基础环境

- **负责远程管理的电脑**安装 Git 和 Windows OpenSSH Client，加入 Worker 所在的虚拟内网。
- **每台 Windows Worker**安装 Git、Python 3.12 和 Chrome，加入虚拟内网。需要远程命令行管理的机器另装 OpenSSH Server。
- **生产 Server 宿主机**准备 Docker 引擎和 Docker Compose。使用受支持的 Windows 桌面宿主机时，可按官方说明安装 Docker Desktop 并启动 Linux 容器引擎。MySQL 和 Redis 按现有生产拓扑配置。 [Docker Windows 安装](https://docs.docker.com/desktop/setup/install/windows-install/)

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

先让双方加入同一个虚拟网络，分配不同的虚拟 IP。然后在被连接设备上用管理员 PowerShell 安装服务。

```powershell
Add-WindowsCapability -Online -Name 'OpenSSH.Server~~~~0.0.1.0'
Get-Service sshd
```

如果没有 `sshd`，先核对安装状态和待重启提示。确认系统组件已安装、`%WINDIR%\System32\OpenSSH\sshd.exe` 存在且服务仍未注册，再按接入手册补注册。按现场地址配置 TCP 22 的入站规则，仅允许实际发起 SSH 的虚拟 IP，并检查安装时生成的宽范围规则。 [组网、服务修复和防火墙完整命令](虚拟内网与Windows-SSH接入.md) · [微软 OpenSSH 安装](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse)

```powershell
Set-Service sshd -StartupType Automatic
Start-Service sshd
Get-Service sshd | Select-Object Name, Status, StartType
```

默认配置下，如果打算用 Worker 的本地管理员账号登录，把下面整段复制到 **Worker 的管理员 PowerShell**。看到提示后，粘贴刚从发起端复制的完整公钥行并按回车。需要授权第二把密钥时，再运行一遍。追加操作会保留已有授权。

```powershell
$k = Join-Path $env:ProgramData 'ssh\administrators_authorized_keys'
$key = (Read-Host '请粘贴以 ssh-ed25519 开头的完整公钥行').Trim()
if ($key -notmatch '^ssh-ed25519\s+[A-Za-z0-9+/]+={0,2}(?:\s+.*)?$') {
    throw '公钥格式不正确，请复制 .pub 文件输出的完整一行'
}
if (!(Test-Path -LiteralPath $k) -or !(Select-String -LiteralPath $k -Pattern $key -SimpleMatch -Quiet)) {
    $key | Out-File -LiteralPath $k -Encoding ascii -Append
}
icacls.exe $k /inheritance:r /grant:r '*S-1-5-32-544:F' '*S-1-5-18:F'
icacls.exe $k
```

检查输出，授权文件权限只应包含 Administrators 和 SYSTEM。已有文件如果还包含其他显式权限，按接入手册清理。普通账号默认写入该账号自己的 `.ssh\authorized_keys`。 [双公钥追加和权限命令](虚拟内网与Windows-SSH接入.md#5-安装中枢与-docker-管理节点的公钥) · [微软授权文件规则](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh-server-configuration)

在 Worker 本机运行 `ssh-keygen.exe -lf "$env:ProgramData\ssh\ssh_host_ed25519_key.pub"`，首次从管理端连接时核对主机指纹并确认。随后从实际管理账号执行免交互验收。

```powershell
Test-NetConnection 10.1.0.25 -Port 22
ssh.exe -o BatchMode=yes -o IdentitiesOnly=yes -i "$env:USERPROFILE\.ssh\taskhub_worker_ed25519" mayn@10.1.0.25 whoami
```

若端口检测失败，查组网、IP 和防火墙。若端口通但返回 `Permission denied (publickey)`，检查目标账号、服务实际读取的授权文件、ACL 和发起端选用的私钥。服务显示 `Running` 只证明进程已启动，`whoami` 成功才证明登录链路可用。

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
git ls-remote --exit-code git@github.com:no-needle/waai_automation.git refs/heads/master
git clone --branch master git@github.com:no-needle/waai_automation.git D:\waai_automation
```

已有仓库时进入目录，用 `git remote get-url origin` 检查地址，确需切换时执行 `git remote set-url origin git@github.com:no-needle/waai_automation.git`。首次连接先核对 GitHub 官方主机指纹。提示认证成功但 GitHub 不提供 shell 属于正常结果，仓库能否读取以 `git ls-remote` 为准。 [GitHub SSH 测试](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/testing-your-ssh-connection) · [GitHub 主机指纹](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)

出现 `Permission denied (publickey)` 时，用 `ssh.exe -vT git@github.com` 查找 `Reading configuration data` 和 `Offering public key`，同时检查文件是否误存为 `config.txt`。如果收到认证成功但仓库读不到，检查 GitHub 账号或 Deploy Key 是否有该仓库的读取权限。如果 TCP 22 网络不通，按官方方式测试 SSH 443。 [GitHub SSH 443](https://docs.github.com/en/authentication/troubleshooting-ssh/using-ssh-over-the-https-port)

## 4. 部署生产 Server 和 Web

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

- 设置管理员初始账号和密码、`TASKHUB_JWT_SECRET`、`TASKHUB_TOKEN`。生产配置文件只保存在部署机器。
- 填写 MySQL 连接，并提前创建 `TASKHUB_MYSQL_DATABASE` 指定的调度库，给连接账号分配对应权限。现有环境中的 `MYSQL_*` 可提供连接参数，非空的对应 `TASKHUB_MYSQL_*` 优先。
- YFLMQ 上复用既有 Redis 时，确认 Docker 网络 `redis-net` 内存在 `redis-copy`，填写 `TASKHUB_REDIS_URL`。另一种部署使用远程 MySQL 和项目内 Redis，将下面的附加编排换成 `compose.redis.yaml`，先执行 `docker compose @taskhubStack up -d --wait redis`。
- 渠道队列走旧网关，单独填写 `TASKHUB_LEGACY_BASE_URL` 和 `TASKHUB_LEGACY_TOKEN`。Worker 网关令牌填写在 `TASKHUB_TOKEN`。

```powershell
$taskhubStack = @('--project-name', 'taskhub', '--env-file', $taskhubConfig,
    '-f', 'deploy/docker/compose.yaml',
    '-f', 'deploy/docker/compose.existing-redis.yaml')
docker compose @taskhubStack config -q
if ($LASTEXITCODE -ne 0) { throw 'Compose 配置校验失败' }
docker compose @taskhubStack up -d --build --wait server web
docker compose @taskhubStack ps
curl.exe -fsS http://127.0.0.1:18088/health
docker compose @taskhubStack exec -T server python -m taskhub_server.check_redis
```

配置公网 Nginx 和内网穿透后，再验收生产域名的 `/health`、登录和渠道队列。旧网关返回 503 时，先核对 `--env-file` 是否指向本次实际填写的文件。改动环境变量后用同一组 Compose 参数重建 Server 容器。可选 MeshCentral、MySQL 初始化和数据迁移按生产手册执行。 [TaskHub 生产部署手册](TaskHub-Docker部署.md)

## 5. 安装并启动 Windows Worker

```powershell
Set-Location D:\waai_automation
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path -LiteralPath '.env')) { Copy-Item '.env.example' '.env' }
notepad.exe .env
```

根 `.env` 中将 `TASKHUB_BASE_URL` 指向生产 HTTPS 入口，填写与 Server 一致的 `TASKHUB_TOKEN`，为每台 Worker 设置唯一 `DEVICE_ID`。按实际任务配置飞书、业务 MySQL 和平台子目录的模板，确保 Worker 能访问相关服务。启动 Scheduler 后在设备管理中确认对应设备在线，再用受控测试任务验证领取、日志、完成回报和上下游生成。

```powershell
.\.venv\Scripts\python.exe -m scheduler
```

需要批次更新时，按手册登记代码目录和重启计划任务，验证计划任务以实际 Worker 账号执行，能读取本机配置并通过 SSH 拉取 GitHub。需要网页远程桌面时，按生产手册部署 MeshCentral 并在 Worker 安装对应 Agent。测试环境使用隔离 SQLite，开发环境的 MySQL 和 Redis 按已有开发配置连接。 [批次更新](TaskHub批次更新.md) · [开发与生产环境边界](开发与生产环境边界.md)
