# -*- coding: utf-8 -*-
"""列出所有 python 进程的命令行和启动时间，用来定位 scheduler。"""
import subprocess

cmd = (
    "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' } | "
    "ForEach-Object { \"$($_.ProcessId)|$($_.CreationDate)|$($_.CommandLine)\" }"
)
out = subprocess.run(
    ["powershell", "-NoProfile", "-Command", cmd],
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
)
rows = []
for line in (out.stdout or "").splitlines():
    parts = line.split("|", 2)
    if len(parts) < 3:
        continue
    rows.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))

rows.sort(key=lambda r: r[1])
print("共 %d 个 python 进程：" % len(rows))
for pid, created, cmdline in rows:
    tag = ""
    if "scheduler" in cmdline:
        tag = "  ★ scheduler"
    elif "taskhub_server" in cmdline:
        tag = "  · gateway"
    elif "vite" in cmdline:
        tag = "  · vite"
    print("  pid=%-6s 启动=%s%s" % (pid, created[:19], tag))
    print("     %s" % cmdline[:100])
