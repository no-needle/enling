$ErrorActionPreference = "Continue"
$log = "D:\spider\p1\logs\install_openssh.txt"
function Log($m) { "$(Get-Date -Format o) $m" | Tee-Object -FilePath $log -Append }
Log "--- winget OpenSSH ---"
winget install --id Microsoft.OpenSSH.Preview -e --accept-package-agreements --accept-source-agreements --disable-interactivity 2>&1 | ForEach-Object { Log $_ }
Log "checking binaries..."
Get-ChildItem "C:\Program Files\OpenSSH*" -Recurse -Filter ssh*.exe -ErrorAction SilentlyContinue | ForEach-Object { Log $_.FullName }
Get-ChildItem "C:\Windows\System32\OpenSSH" -ErrorAction SilentlyContinue | ForEach-Object { Log $_.FullName }
Get-Service *ssh* -ErrorAction SilentlyContinue | ForEach-Object { Log ("svc {0}={1}" -f $_.Name, $_.Status) }
# also try DISM
Log "--- DISM attempt ---"
dism /Online /Add-Capability /CapabilityName:OpenSSH.Server~~~~0.0.1.0 2>&1 | ForEach-Object { Log $_ }
Log "--- end ---"
