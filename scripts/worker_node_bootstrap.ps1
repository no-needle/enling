# 在工作节点 10.1.0.3 上执行（代码目录 D:\waai_automation）
# 管理节点本机 TaskHub：http://10.1.0.2:8088
#
# 用法（在 10.1.0.3 PowerShell）：
#   cd D:\waai_automation
#   powershell -ExecutionPolicy Bypass -File .\scripts\worker_node_bootstrap.ps1

$ErrorActionPreference = "Stop"
$Root = if ($PSScriptRoot) {
    Split-Path -Parent $PSScriptRoot
} else {
    "D:\waai_automation"
}
Set-Location $Root

$Hub = "http://10.1.0.20:8088"
$Token = "local-dev-hb"
$DeviceId = "waai003"

Write-Host "检查管理端连通: $Hub"
try {
    $r = Invoke-WebRequest -Uri "$Hub/api/admin/devices" -Headers @{
        "X-Auth-Token" = $Token
    } -UseBasicParsing -TimeoutSec 8
    Write-Host "管理端 OK status=$($r.StatusCode)"
} catch {
    Write-Error "无法访问管理端 $Hub ：$($_.Exception.Message)`n请确认本机防火墙放行 8088，且 python -m taskhub_server --host 0.0.0.0 已启动。"
}

$EnvFile = Join-Path $Root ".env"
$lines = @()
if (Test-Path $EnvFile) {
    $lines = Get-Content $EnvFile -Encoding UTF8
}
function Set-EnvLine([string[]]$src, [string]$key, [string]$value) {
    $found = $false
    $out = foreach ($ln in $src) {
        if ($ln -match ("^\s*" + [regex]::Escape($key) + "\s*=")) {
            $found = $true
            "${key}=${value}"
        } else {
            $ln
        }
    }
    if (-not $found) {
        $out = @($out) + "${key}=${value}"
    }
    return $out
}

$lines = Set-EnvLine $lines "TASKHUB_BASE_URL" $Hub
$lines = Set-EnvLine $lines "TASKHUB_TOKEN" $Token
$lines = Set-EnvLine $lines "DEVICE_ID" $DeviceId
$lines = Set-EnvLine $lines "SCHEDULER_HEARTBEAT_SECONDS" "30"
$lines | Set-Content -Path $EnvFile -Encoding UTF8
Write-Host "已写入 $EnvFile ：TASKHUB_BASE_URL=$Hub DEVICE_ID=$DeviceId"

Write-Host "启动 scheduler（前台，Ctrl+C 结束）…"
python -m scheduler
