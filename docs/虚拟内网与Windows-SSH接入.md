# 虚拟内网与 Windows SSH 接入手册

本文说明 Docker 宿主机、运维节点和 Windows Worker 的虚拟内网接入。TaskHub 生产 Docker 宿主机是 YFLMQ（`10.1.0.7`）。下文组网和 SSH 示例中，中枢地址为 `10.1.0.4`，Worker 地址为 `10.1.0.25`，按实际节点地址填写。先加入虚拟网络，再从实际发起连接的机器验收。需要远程命令行管理时，可按本文开启 Worker 入站 SSH。 [TaskHub 生产部署与运维](TaskHub环境安装与部署.md#server)

## 1. 看清连接方向

- **组网客户端 → 中继端。** 按组网工具的配置连接中继，同一虚拟网络内的设备通过各自的虚拟 IP 通信。截图中的中继采用 QUIC，外层需能访问该中继的 UDP `6660`。
- **运维节点 → Worker SSH。** 管理员或已有运维工具需要命令行访问时，连接 Worker 的虚拟 IP 和 TCP `22`。本手册写入的是这条链路的入站授权公钥。
- **Worker、后台和飞书 → TaskHub HTTPS。** 生产入口是 `https://taskhub.waai.space/`。Worker 用 `TASKHUB_BASE_URL` 和网关令牌上报心跳、领取任务和回报结果，启用批次更新后也通过此入口轮询更新指令。飞书使用同域下的任务接口。
- **公网 Nginx → 穿透入口 → Docker Web。** 公网 Nginx 终止 TLS，通过现场的内网穿透端点访问 YFLMQ 上的 Docker Web。穿透客户端在 YFLMQ 时，通常回源到本机 `127.0.0.1:18088`。 [公网入口配置](TaskHub环境安装与部署.md#配置公网-nginx-与内网穿透)
- **Worker → MySQL。** 短信接码、商品和规格写入等业务访问生产 MySQL。使用同机数据服务编排时，按需把 `MYSQL_BIND` 绑定到宿主机内网 IP，仅向授权 Worker 开放 TCP `3306`。Worker 的 `MYSQL_HOST` 填实际服务地址。Redis 由 Server 通过内部网络连接，用于转发任务通知。
- **Docker 宿主机代理和 Worker → Git 远端。** 各自用本机运行账号通过 SSH 拉取 `origin`，私钥留在本机，公钥登记在 Git 服务。分别验收 Docker 宿主机代理和 Scheduler 账号的 Git SSH。Worker 更新由本机计划任务重启。 [批次更新配置](TaskHub环境安装与部署.md#发起批次)
- **Mesh Agent → MeshCentral。** 使用远程桌面时，Worker 上的 Agent 主动连接单独部署的 MeshCentral。 [MeshCentral 部署说明](../README.md)

例如中枢通过虚拟网段连接 `10.1.0.25:22`，Worker 则连接 `https://taskhub.waai.space/`。生产 SSH 只开放给需要登录的虚拟内网地址。

## 2. 配置 NAT 穿透和虚拟网卡

在中枢与 Worker 分别打开组网客户端。按截图中的表单配置以下项目。

- **配置名称**填写便于识别的名称，例如「哇爱局域网」。
- **网络编号**使用运维分发的同一编号。两端一致后才会进入同一个虚拟网段。
- **服务器地址**填写运维提供的中继地址，截图格式为 `quic://<中继地址>:6660`。防火墙或网关规则应允许客户端访问对应地址和端口。
- **自定义虚拟 IP**每台机器单独分配。截图中的中枢地址是 `10.1.0.4`。本次 Worker 示例为 `10.1.0.25`。不要在 Worker 再填写 `10.1.0.4`，并确认虚拟网段与本机现有路由没有冲突。
- **MTU**按截图使用 `1380`。**虚拟网卡模式**选择 `TUN（三层）`。按当前环境的组网配置保持一致。

两端完成配置并连接后，检查节点列表里的虚拟地址。可在 Worker 上跑 `Get-NetIPAddress -AddressFamily IPv4` 核对网卡地址。若同地址出现在两台机器上，先纠正 IP 分配，再测试服务。

YFLMQ 上的穿透客户端与 Docker 同机时，使用 Compose 默认 Web 发布地址 `127.0.0.1:18088`。如果公网 Nginx 已加入虚拟网且直接回源到 YFLMQ，先启动组网取得 `10.1.0.7`，再用 `TASKHUB_HTTP_BIND=10.1.0.7` 发布 Web，并把该端口限定给反代的实际来源。此时在公网 Nginx 主机上用 `http://10.1.0.7:18088/health` 检查回源。 [TaskHub 生产部署与运维](TaskHub环境安装与部署.md#server)

## 3. 在 Windows Worker 安装 OpenSSH Server

在**要被远程登录的 Windows 设备**上，以管理员身份打开 PowerShell。全新安装先注册组件，再按下一节收窄防火墙并启动服务。已有 SSH 连接的设备从本机控制台调整，以便在限制范围后检查其他管理入口。

```powershell
$capabilityName = 'OpenSSH.Server~~~~0.0.1.0'
$capability = Get-WindowsCapability -Online -Name $capabilityName
if ($capability.State -ne 'Installed') {
    Add-WindowsCapability -Online -Name $capabilityName
}

Get-Service -Name sshd -ErrorAction SilentlyContinue | Select-Object Name, Status, StartType
```

如果报告找不到 `sshd`，先确认能力包状态为 `Installed`，且本次安装没有等待重启。系统组件已安装但服务仍缺失时，优先修复组件。只有确认本机使用系统自带版、`sshd.exe` 已存在且 `sshd` 尚未注册，才按下面的命令补注册。用第三方安装包的设备按该安装包的维护方式处理。

```powershell
$sshdExe = Join-Path $env:WINDIR 'System32\OpenSSH\sshd.exe'
if (-not (Test-Path -LiteralPath $sshdExe)) {
    throw 'OpenSSH Server 程序不存在，请先完成系统组件安装。'
}
if (-not (Get-Service -Name sshd -ErrorAction SilentlyContinue)) {
    New-Service -Name sshd -DisplayName 'OpenSSH SSH Server' `
        -BinaryPathName ('"{0}"' -f $sshdExe) -StartupType Automatic
}
```

若服务已存在但启动失败，查看 `OpenSSH/Operational` 事件日志和 `sshd_config`，并确认 SSH 主机密钥文件存在且权限正确。 [微软 OpenSSH 安装参考](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse) · [微软安装故障排查](https://learn.microsoft.com/en-us/troubleshoot/windows-server/system-management-components/cant-install-openssh-features)

## 4. 仅向指定虚拟地址开放 TCP 22

仍在 Worker 的管理员 PowerShell 执行。按实际环境替换中枢和 Worker 的虚拟 IP。如果 Docker 管理节点从其他虚拟 IP 发起连接，把该**实际来源地址**加入列表。容器的连接有时经宿主机 NAT 转发，查看 Worker 实际收到的来源地址再填写。

```powershell
$workerIp = '10.1.0.25'
$sshSources = @('10.1.0.4')
$ruleName = 'TaskHub-SSH-Overlay'

if (Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue) {
    Set-NetFirewallRule -Name $ruleName -Enabled True -Profile Any `
        -LocalAddress $workerIp -RemoteAddress $sshSources
} else {
    New-NetFirewallRule -Name $ruleName -DisplayName 'TaskHub SSH 虚拟内网' `
        -Direction Inbound -Action Allow -Enabled True -Profile Any `
        -Protocol TCP -LocalPort 22 -LocalAddress $workerIp -RemoteAddress $sshSources
}

Get-NetFirewallRule -Name $ruleName | Get-NetFirewallAddressFilter
```

OpenSSH 安装时可能已自动启用 `OpenSSH-Server-In-TCP`，以前手动配置的设备也可能已有名为 `sshd` 的放行规则。Windows 防火墙的允许规则会叠加。如果这台设备仅需虚拟网 SSH，从本机控制台核对并停用宽泛规则后再启动 `sshd`。公司下发的防火墙策略由管理员复核。 [微软 OpenSSH 防火墙说明](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse)

```powershell
Get-NetFirewallRule -PolicyStore ActiveStore -Name 'OpenSSH-Server-In-TCP', 'sshd' -ErrorAction SilentlyContinue |
    Get-NetFirewallAddressFilter

# 确认旧规则范围过宽且不再承担原有用途后，只停用对应规则。
# Disable-NetFirewallRule -Name 'OpenSSH-Server-In-TCP'
# Disable-NetFirewallRule -Name 'sshd'

Set-Service -Name sshd -StartupType Automatic
Start-Service -Name sshd
```

## 5. 安装中枢与 Docker 管理节点的公钥

如果 SSH 登录用户属于 Windows 本地管理员组，默认 `sshd_config` 使用 `C:\ProgramData\ssh\administrators_authorized_keys`。该文件可对满足默认组规则的管理员账号授权，应只放经过确认的运维公钥。普通用户默认使用其用户目录的 `.ssh\authorized_keys`，按目标账号配置权限。

按[管理端密钥说明](TaskHub环境安装与部署.md#在发起连接的电脑生成并取得公钥)取得公钥。单台管理机只需将下方变量改为 `$publicKeyNames = @('taskhub_worker_ed25519.pub')`。两台管理机的示例文件为 `yflmq-hub-control.pub` 和 `vnt-docker-access.pub`。每个文件是一整行 `ssh-ed25519` 公钥，可先用 `ssh-keygen.exe -lf <公钥文件>` 同密钥持有人核验指纹。文件放到 Worker 的 `C:\TaskHubConfig\ssh-public\`，实际目录可调整。各自的私钥留在原发起端。

在 Worker 的管理员 PowerShell 执行下面命令。它保留文件中原有授权、追加指定的公钥，并将访问权限限制为系统和本地管理员组。脚本按 SID 设置权限，以兼容中文和英文 Windows。

```powershell
$publicKeyDir = 'C:\TaskHubConfig\ssh-public'
$sshDir = Join-Path $env:ProgramData 'ssh'
$authorizedKeys = Join-Path $sshDir 'administrators_authorized_keys'
$publicKeyNames = @('yflmq-hub-control.pub', 'vnt-docker-access.pub')

$newKeys = foreach ($name in $publicKeyNames) {
    $source = Join-Path $publicKeyDir $name
    $lines = @(Get-Content -LiteralPath $source -ErrorAction Stop |
        ForEach-Object { $_.Trim() } | Where-Object { $_ })
    if ($lines.Count -ne 1 -or $lines[0] -notmatch '^ssh-ed25519\s+[A-Za-z0-9+/]+={0,2}(\s+.*)?$') {
        throw "公钥文件格式无效：$source"
    }
    $lines[0]
}

New-Item -ItemType Directory -Path $sshDir -Force | Out-Null
$oldKeys = @()
if (Test-Path -LiteralPath $authorizedKeys) {
    $oldKeys = @(Get-Content -LiteralPath $authorizedKeys -Encoding UTF8 -ErrorAction Stop)
} else {
    New-Item -ItemType File -Path $authorizedKeys | Out-Null
}

$admins = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$system = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$acl = Get-Acl -LiteralPath $authorizedKeys
$acl.SetAccessRuleProtection($true, $false)
foreach ($entry in @($acl.Access)) {
    $acl.RemoveAccessRuleSpecific($entry)
}
foreach ($identity in @($admins, $system)) {
    $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $identity, 'FullControl', 'Allow'
    )
    $acl.AddAccessRule($rule)
}
$acl.SetOwner($admins)
Set-Acl -LiteralPath $authorizedKeys -AclObject $acl -ErrorAction Stop

$mergedKeys = @($oldKeys)
foreach ($key in $newKeys) {
    if ($mergedKeys -cnotcontains $key) {
        $mergedKeys += $key
    }
}
$encoding = [System.Text.UTF8Encoding]::new($false)
[System.IO.File]::WriteAllLines($authorizedKeys, [string[]]$mergedKeys, $encoding)
icacls.exe $authorizedKeys
```

权限输出只应有 `SYSTEM` 与 `BUILTIN\Administrators` 对应的组或本地化名称。若登录被拒，先确认目标用户所属的组、有效的 `AuthorizedKeysFile`、文件 ACL 和公钥内容。改动了 `sshd_config` 时，在本机用 `sshd.exe -t` 校验后再重启 `sshd`。 [微软 Windows 公钥认证](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_keymanagement) · [微软 Windows OpenSSH 配置](https://learn.microsoft.com/en-us/windows-server/administration/OpenSSH/openssh-server-configuration)

## 6. 从两端验收

**先在 Worker 本机确认服务与端口。** 服务状态 `Running` 只确认进程启动，继续检查 SSH 端口确实监听。

```powershell
Get-Service -Name sshd | Select-Object Name, Status, StartType
Get-NetTCPConnection -LocalPort 22 -State Listen
```

**再从中枢或实际管理节点确认虚拟网通路和公钥。** 首次连接可以先去掉下文的 `-o BatchMode=yes`，从 Worker 控制台核对主机密钥指纹与客户端提示。例如默认安装的 Ed25519 主机公钥可用 `ssh-keygen.exe -lf "$env:ProgramData\ssh\ssh_host_ed25519_key.pub"` 查看。通过核对后在实际发起账号的 `known_hosts` 中记录，再带 `BatchMode=yes` 验收免交互连接。

```powershell
# 用授权的实际 Windows 用户名和中枢本地私钥文件路径替换占位值。
$workerLogin = 'Windows登录用户@10.1.0.25'
$privateKey = 'C:\TaskHubConfig\ssh-private\中枢管理密钥'
Test-NetConnection 10.1.0.25 -Port 22
ssh -o BatchMode=yes -o IdentitiesOnly=yes -i $privateKey $workerLogin hostname
```

若 Docker 宿主机或独立运维节点也负责远程登录，用其 SSH 客户端和对应私钥分别验证。需要诊断容器出站路由时，可在已运行的 Server 容器中单独检查 TCP 通路。复用生产部署已填写的 PowerShell `$taskhubStack` 参数，项目名、环境文件和 Compose 列表须与当前部署一致。

```powershell
docker compose @taskhubStack exec -T server python -c "import socket; socket.create_connection(('10.1.0.25', 22), 5).close(); print('Worker SSH TCP reachable')"
```

**最后从 Worker 检查 TaskHub 和 MySQL。** 执行 `curl.exe -fsS https://taskhub.waai.space/health`，再启动 `python -m scheduler`，在管理台确认心跳。MySQL 也在示例中枢部署时，用 `Test-NetConnection 10.1.0.4 -Port 3306` 检查连通性。MySQL 单独托管时，改用实际数据库地址。端口连通后，用业务账号验证读取所需表。 [公网及 WebSocket 验收](TaskHub环境安装与部署.md#验收公网入口与回滚)

## 7. 常见故障定位

- **虚拟 IP 没出现，或 TCP 超时。** 核对两端网络编号、中继连通性、节点虚拟 IP、网段冲突、防火墙的来源 IP 和宿主机绑定地址。
- **22 端口拒绝连接。** 先确认测试目标是 Worker 的虚拟地址。到 Worker 检查 `sshd` 是否在运行，`22` 是否监听，以及是否有防火墙、服务绑定限制。
- **出现 `Permission denied (publickey)`。** 说明已连接 SSH 服务。核对登录账号、配套私钥、公钥文件位置及 ACL 是否符合要求，再查看 `OpenSSH/Operational`。用 `ssh -v` 定位客户端选择了哪把密钥，分享诊断前去掉用户和本机路径等敏感信息。
- **宿主机能连，Docker 中连不上。** 用容器内 TCP 检查定位。确认容器出站能经宿主机进入虚拟网，以及映射后实际来源是否在 Worker 防火墙的允许范围内。
- **SSH 登录正常，更新仍显示 Git fetch 失败。** 用发生故障一侧的 Docker 宿主机代理或 Scheduler 运行账号，检查其 `origin`、私钥、`known_hosts` 和发布分支。Worker 拉取成功但重启失败时，检查本机计划任务的名称和运行权限。 [批次更新部署](TaskHub环境安装与部署.md#发起批次)
