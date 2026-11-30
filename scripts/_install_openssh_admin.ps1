$ErrorActionPreference = "Continue"
$log = "D:\spider\p1\logs\install_openssh.txt"
function Log($m) { "$(Get-Date -Format o) $m" | Tee-Object -FilePath $log -Append }
try {
  Log "--- retry install ---"
  $name = "OpenSSH.Server~~~~0.0.1.0"
  $c = Get-WindowsCapability -Online -Name $name
  Log ("state={0}" -f $c.State)
  if ($c.State -ne "Installed") {
    Log "Add-WindowsCapability ..."
    $r = Add-WindowsCapability -Online -Name $name
    Log ("RestartNeeded={0}" -f $r.RestartNeeded)
  }
  $c2 = Get-WindowsCapability -Online -Name $name
  Log ("after state={0}" -f $c2.State)
  if (Get-Service sshd -ErrorAction SilentlyContinue) {
    Set-Service -Name sshd -StartupType Automatic
    Start-Service sshd
    Log ("sshd={0}" -f (Get-Service sshd).Status)
  } else {
    Log "sshd service missing"
  }
  if (-not (Get-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -Name "OpenSSH-Server-In-TCP" -DisplayName "OpenSSH Server (sshd)" -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 | Out-Null
    Log "firewall ok"
  }
  Get-ChildItem C:\Windows\System32\OpenSSH | ForEach-Object { Log $_.Name }
  Log "--- done ---"
} catch {
  Log ("ERROR: " + $_.Exception.Message)
  Log $_.ScriptStackTrace
  exit 1
}
