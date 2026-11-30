$ErrorActionPreference='Continue'
$log='D:\spider\p1\logs\install_openssh.txt'
function Log($m){ "$(Get-Date -Format o) $m" | Tee-Object -FilePath $log -Append }
Log '--- portable OpenSSH install ---'
$src='D:\spider\p1\.cache\openssh\OpenSSH-Win64'
$target='C:\Program Files\OpenSSH'
New-Item -ItemType Directory -Force -Path $target | Out-Null
Copy-Item -Path (Join-Path $src '*') -Destination $target -Recurse -Force
Log "copied to $target"
Push-Location $target
try {
  powershell -ExecutionPolicy Bypass -File .\install-sshd.ps1 2>&1 | ForEach-Object { Log $_ }
} catch { Log ("install-sshd ERROR: " + $_.Exception.Message) }
Pop-Location
Set-Service -Name sshd -StartupType Automatic -ErrorAction SilentlyContinue
Start-Service sshd -ErrorAction SilentlyContinue
Get-Service sshd,ssh-agent -ErrorAction SilentlyContinue | ForEach-Object { Log ("$($_.Name)=$($_.Status)/$($_.StartType)") }
if(-not (Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)){
  New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 | Out-Null
  Log 'firewall created'
} else { Enable-NetFirewallRule -Name 'OpenSSH-Server-In-TCP'; Log 'firewall enabled' }
Get-ChildItem $target -Filter 'ssh*.exe' | ForEach-Object { Log $_.FullName }
Log '--- portable done ---'
