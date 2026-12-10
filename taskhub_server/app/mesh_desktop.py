"""使用 MeshCentral 官方 CLI，为单个设备签发短时桌面分享。"""

# os：读取 MeshCentral 服务账号和 CLI 位置。
import os
# subprocess：不经 shell 调用 CLI，凭据留在环境变量中。
import subprocess
# urllib.parse：验证 CLI 返回的地址来源和系统配置一致。
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def desktop_url(base, node, *, preview=False):
    cli = os.getenv("TASKHUB_MESHCTRL_PATH", "").strip()
    # 官方 CLI 从 MESHCTRL_LOGINUSER、MESHCTRL_LOGINPASS 或 MESHCTRL_TOKEN 读取凭据。
    if not cli or not (os.getenv("MESHCTRL_LOGINPASS") or os.getenv("MESHCTRL_TOKEN")):
        raise RuntimeError("Server 未配置 MeshCentral 免密连接凭据或 CLI")
    try:
        result = subprocess.run(
            ["node", cli, "DeviceSharing", "--url", "wss://" + base.removeprefix("https://"),
             "--id", node, "--add", "TaskHub Desktop", "--duration", "5", "--type", "desktop",
             "--consent", "notify", *(["--viewonly"] if preview else [])],
            capture_output=True, encoding="utf-8", errors="replace", timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("MeshCentral 会话签发失败或超时") from None
    line = next((item[5:].strip() for item in result.stdout.splitlines() if item.startswith("URL: ")), "")
    expected, issued = urlsplit(base), urlsplit(line)
    if (result.returncode or issued.scheme != "https" or issued.netloc != expected.netloc
            or issued.path != expected.path.rstrip("/") + "/sharing" or not issued.query):
        # CLI 输出可能含临时令牌，错误信息不返回原始输出。
        raise RuntimeError("MeshCentral 未签发有效的桌面会话")
    query = [*parse_qsl(issued.query, keep_blank_values=True), ("taskhub_autoconnect", "1")]
    if preview:
        query.append(("taskhub_snapshot", "1"))
    return urlunsplit((issued.scheme, issued.netloc, issued.path, urlencode(query), ""))
