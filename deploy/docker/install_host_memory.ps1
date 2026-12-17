<#
.SYNOPSIS
为当前 Windows 用户安装 TaskHub 整机内存采集任务，登录后每 10 秒更新一次快照。
.DESCRIPTION
先用控制台版 Python 验证采样，再由任务计划程序用同一目录的 pythonw.exe 无窗口运行。
容器会只读挂载整个采样目录，因此必须使用独立目录，不能把业务配置或凭据一起挂进去。
脚本只打印 compose.env 需要的设置，不读取或改写配置，也不保存登录密码。
#>
[CmdletBinding()]
param([ValidateNotNullOrEmpty()][string]$Directory = 'D:\TaskHubConfig\host-memory')

$ErrorActionPreference = 'Stop'
$taskName = 'TaskHub Host Memory'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$sid = $identity.User.Value
$description = "TaskHub host_memory.py ($sid)"

# 只接管本脚本为当前账号创建的任务。枚举根目录能让权限错误直接中止，避免误当成首次安装。
$old = Get-ScheduledTask -TaskPath '\' | Where-Object { $_.TaskName -eq $taskName }
if ($old) {
    $owner = $old.Principal.UserId
    if ($owner -and $owner -notmatch '^S-1-') {
        # 任务计划程序可能返回本地用户名、域账号或 SID，统一转换后再比较。
        $owner = [Security.Principal.NTAccount]::new($owner).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    if ($owner -ne $sid -or $old.Description -ne $description) {
        throw "同名任务不属于当前用户的 TaskHub 内存采集器，已保留原任务。"
    }
}

# 任务启动时的工作目录由 Windows 决定，脚本和采样目录都要传绝对路径。
$collector = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\taskhub_server\host_memory.py')).ProviderPath
if ($Directory -notmatch '^[A-Za-z]:[\\/]') { throw '请指定带盘符的绝对目录。' }
$Directory = [IO.Path]::GetFullPath($Directory).TrimEnd('\')
if ($Directory.Length -le 2) { throw '不能把整个磁盘挂载给容器，请指定独立子目录。' }
if (Test-Path -LiteralPath $Directory) {
    $other = Get-ChildItem -LiteralPath $Directory -Force | Where-Object { $_.Name -ne 'memory.json' } | Select-Object -First 1
    if ($other) { throw '采样目录含其他文件，请使用空目录或原有的独立采样目录。' }
}
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (!(Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw "未找到同一 Python 安装中的 $pythonw。" }

# --once 会创建目录并原子替换快照。先检查退出码，避免把上次遗留的文件当成本次成功。
& $python $collector --directory $Directory --once
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath (Join-Path $Directory 'memory.json') -PathType Leaf)) {
    throw '单次采样失败，未更改计划任务。'
}

# Interactive 复用当前用户的登录会话，Limited 不请求提权。零时限取消任务默认运行时长限制。
$arguments = '"{0}" --directory "{1}"' -f $collector, $Directory
$task = @{
    TaskName = $taskName
    TaskPath = '\'
    Action = New-ScheduledTaskAction -Execute $pythonw -Argument $arguments
    Principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
    Trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid
    Settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
}
if ($old) {
    # 更新定义不会改变已启动进程的参数。仅在启动路径或目录变更时停掉旧实例。
    Set-ScheduledTask @task | Out-Null
    if ($old.State -in 'Running', 'Queued' -and
        ($old.Actions[0].Execute -ne $pythonw -or $old.Actions[0].Arguments -ne $arguments)) {
        Stop-ScheduledTask -InputObject $old
        for ($i = 0; $i -lt 50; $i++) {
            if ((Get-ScheduledTask -TaskName $taskName -TaskPath '\').State -notin 'Running', 'Queued') { break }
            Start-Sleep -Milliseconds 100
        }
        if ($i -eq 50) { throw '旧采集任务仍在退出，请稍后重新执行安装脚本。' }
    }
} else {
    # 首次注册不强制覆盖同名任务。重复执行由 IgnoreNew 保证最多只有一个常驻实例。
    Register-ScheduledTask @task -Description $description | Out-Null
}
Start-ScheduledTask -TaskName $taskName -TaskPath '\'
# 启动请求会立即返回。等待片刻再检查状态，避免把 pythonw.exe 无法启动误报为安装成功。
Start-Sleep -Seconds 1
$running = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
if ($running.State -ne 'Running') { throw "任务状态为 $($running.State)，请在任务计划程序中检查 $taskName。" }
Write-Host "已启动 $taskName。请在 compose.env 中设置以下变量，并重新创建 TaskHub 服务容器。"
Write-Host "TASKHUB_HOST_MEMORY_DIR=$($Directory.Replace('\', '/'))"
