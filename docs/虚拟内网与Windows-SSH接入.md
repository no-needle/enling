# 虚拟内网与 Windows SSH 接入手册

本文适用于中枢、Docker 管理节点和 Windows Worker 通过虚拟内网通信的部署。示例拓扑为中枢 `10.1.0.4`、Worker `10.1.0.25`。先把两端加入同一个虚拟网络，再按需开启 Worker 的 SSH，最后从实际调用机器验收。

## 1. 看清连接方向

- **组网客户端 → 中继端。** 按组网工具的配置连接中继，同一虚拟网络内的设备通过各自的虚拟 IP 通信。截图中的中继采用 QUIC，外层需能访问该中继的 UDP `6660`。
- **中枢或 Docker 管理节点 → Worker。** 管理员或已有运维工具需要命令行访问时，连接 Worker 的**虚拟 IP 和 TCP `22`**。本手册写入的是这条链路的入站授权公钥。
- **Worker → TaskHub。** Worker 用 `TASKHUB_BASE_URL` 和网关令牌访问 TaskHub 的 HTTP(S) 接口，负责心跳、领取和回报任务。普通调度不依赖 Worker 的入站 SSH。
- **Server 或 Worker → Git 远端。** Windows 托管更新由各目标机器的本机服务账号通过 SSH 拉取 `origin`。该账号的 Git 私钥留在本机，对应公钥登记到 Git 服务。远程登录 Worker 成功后，仍要单独核对本机服务账号能否拉取仓库。 [批次更新部署](TaskHub批次更新.md)

例如中枢通过虚拟网段连接 `10.1.0.25:22`，同一台 Worker 用 `http://10.1.0.4:18088` 访问 Compose 部署的 TaskHub。两条连接方向相反，端口也不同。SSH 的 `22` 端口不需要从公网做端口映射。

## 2. 配置 NAT 穿透和虚拟网卡

在中枢与 Worker 分别打开组网客户端。按截图中的表单配置以下项目。

- **配置名称**填写便于识别的名称，例如「哇爱局域网」。
- **网络编号**使用运维分发的同一编号。两端一致后才会进入同一个虚拟网段。
- **服务器地址**填写运维提供的中继地址，截图格式为 `quic://<中继地址>:6660`。防火墙或网关规则应允许客户端访问对应地址和端口。
- **自定义虚拟 IP**每台机器单独分配。截图中的中枢地址是 `10.1.0.4`。本次 Worker 示例为 `10.1.0.25`。不要在 Worker 再填写 `10.1.0.4`，并确认虚拟网段与本机现有路由没有冲突。
- **MTU**按截图使用 `1380`。**虚拟网卡模式**选择 `TUN（三层）`。按当前环境的组网配置保持一致。

两端完成配置并连接后，检查节点列表里的虚拟地址。可在 Worker 上跑 `Get-NetIPAddress -AddressFamily IPv4` 核对网卡地址。若同地址出现在两台机器上，先纠正 IP 分配，再测试服务。

如果 TaskHub 入口用 Docker Compose，示例默认监听宿主机回环地址。要让外部 Worker 从虚拟内网访问，可把发布地址绑定中枢虚拟 IP（如 `TASKHUB_HTTP_BIND=10.1.0.4`），或由可从虚拟内网访问的反向代理转发。先启动组网使宿主机获得该地址，再启动绑定它的服务。Worker 配置使用实际端口或 HTTPS 域名。 [Docker 部署](TaskHub-Docker部署.md)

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

从中枢管理员取得本次提供的两条公钥，分别保存为 `yflmq-hub-control.pub` 和 `vnt-docker-access.pub`。每个文件是一整行 `ssh-ed25519` 公钥，可先用 `ssh-keygen.exe -lf <公钥文件>` 同密钥持有人核验指纹。文件放到 Worker 的 `C:\TaskHubConfig\ssh-public\`，实际目录可调整。两把私钥分别留在原发起端。

在 Worker 的管理员 PowerShell 执行下面命令。它保留文件中原有授权、追加这两条公钥，并将访问权限限制为系统和本地管理员组。脚本按 SID 设置权限，以兼容中文和英文 Windows。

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

若 Docker 管理节点也负责 SSH，需在该节点的真实 SSH 客户端环境用第二把私钥分别验证。TaskHub 应用容器默认没有配置管理私钥或 SSH 客户端；纯网络排查可在已运行的应用容器里检查 TCP 是否可达。将 `<配置路径>` 换成实际 Compose 环境文件路径。

```powershell
docker compose -f deploy/docker/compose.yaml --env-file "<配置路径>" exec -T server python -c "import socket; socket.create_connection(('10.1.0.25', 22), 5).close(); print('Worker SSH TCP reachable')"
```

Worker 到 Server 的方向也单独检查。如果使用内网 Compose 示例地址，可从 Worker 请求 `http://10.1.0.4:18088/health`，再启动 `python -m scheduler` 查看管理台心跳。SSH 登录失败与任务领取失败分别按各自的目标端口、网络和身份排查。

## 7. 常见故障定位

- **虚拟 IP 没出现，或 TCP 超时。** 核对两端网络编号、中继连通性、节点虚拟 IP、网段冲突、防火墙的来源 IP 和宿主机绑定地址。
- **22 端口拒绝连接。** 先确认测试目标是 Worker 的虚拟地址。到 Worker 检查 `sshd` 是否在运行，`22` 是否监听，以及是否有防火墙、服务绑定限制。
- **出现 `Permission denied (publickey)`。** 说明已连接 SSH 服务。核对登录账号、配套私钥、公钥文件位置及 ACL 是否符合要求，再查看 `OpenSSH/Operational`。用 `ssh -v` 定位客户端选择了哪把密钥，分享诊断前去掉用户和本机路径等敏感信息。
- **宿主机能连，Docker 中连不上。** 用容器内 TCP 检查定位。确认容器出站能经宿主机进入虚拟网，以及映射后实际来源是否在 Worker 防火墙的允许范围内。
- **SSH 登录正常，更新仍显示 Git fetch 失败。** 换到本机实际运行 Server 或 Worker 的服务账号，检查其 `origin`、私钥、`known_hosts`、远端分支与重启计划任务。 [批次更新排障](TaskHub批次更新.md)
