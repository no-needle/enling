# 仅修复现有交互式 Worker 的恢复策略，保留各设备自己的网关、账号和启动命令。
# 在目标机管理员 PowerShell 执行。配置后可用 Start-ScheduledTask 手动启动。
[CmdletBinding()]
param([string]$TaskName = 'WAAI Scheduler')

$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskPath '\' -TaskName $TaskName
$user = $task.Principal.UserId
if (!$user -or $task.Principal.LogonType -ne 'Interactive') {
    throw '需要已有的交互式 Worker 计划任务，以便浏览器使用登录桌面。'
}

# 保留已有触发器。没有触发器的旧设备在该账号登录时自动启动。
$settings = $task.Settings
$settings.RestartInterval = 'PT1M'
$settings.RestartCount = 999
$settings.ExecutionTimeLimit = 'PT0S'
$settings.MultipleInstances = 'IgnoreNew'
$params = @{ TaskName = $TaskName; TaskPath = '\'; Settings = $settings }
if (!$task.Triggers) {
    $params.Trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
}
# 只改配置，不中断正在执行的上架任务。异常退出由 Windows 负责恢复。
Set-ScheduledTask @params | Out-Null
$updated = Get-ScheduledTask -TaskName $TaskName -TaskPath '\'
if (!$updated.Triggers -or $updated.Settings.RestartCount -ne 999 -or
    $updated.Settings.RestartInterval -ne 'PT1M' -or $updated.Settings.MultipleInstances -ne 'IgnoreNew') {
    throw '计划任务恢复配置未生效，请检查任务计划程序。'
}
$updated | Select-Object TaskName, State, @{Name='Retries';Expression={$_.Settings.RestartCount}}
