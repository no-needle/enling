"""在本机启动官方 DSH，工作目录仅放本轮发现的恩零技能和目录，工作目录不提供安全隔离。"""

import getpass  # 仅在本机终端输入短期委托，避免共享后台登录凭据。
import hashlib  # 网关源地址摘要用作安全的目录名，避免同编号的跨网关账号共用历史。
import sys  # 只有独立交互终端才能续期，禁止从管道读凭据。
import threading  # 续期等待输入时仍要读取 DSH 的输出，避免管道堵塞。
from urllib.parse import urlsplit  # 发送委托前校验网关地址，远程只接受 HTTPS。
import requests  # 向指定网关查询已认证账号，不信任未验证的本地令牌内容。
import tempfile  # 临时连接文件随进程关闭清理，不写入工作区或 DSH 配置。
from dotenv import dotenv_values  # 只从助手配置读取网关地址。
import json  # JSON 也是合法的 YAML，避免 Windows 路径转义破坏插件配置。
import os  # 复制环境并仅为子进程设置 DSH 配置位置与运行时搜索路径。
from pathlib import Path  # 根据仓库位置查找锁定版本的 Windows 运行时。
import subprocess  # 直接调用 Node 入口，避免全局命令解析到其他版本。

from scripts.prepare_dsh import _prepare  # 每次启动重新扫描应用，不复用过期目录。


def _identity(address, token):
    """离线启动使用一次性目录。在线启动和续期均要求网关确认账号。"""
    base = urlsplit(address)
    if (not base.hostname or base.username is not None or base.path not in ("", "/") or base.query
            or base.fragment or (base.scheme != "https" and not (
                base.scheme == "http" and base.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("网关地址无效")
    result = requests.get(address.rstrip("/")+"/api/agent/v1/identity", timeout=10,
                          allow_redirects=False, headers={"Authorization":"Bearer "+token})
    if result.status_code != 200:
        raise ValueError("网关拒绝委托")
    uid = result.json()["user_id"]
    if type(uid) is not int or uid <= 0:
        raise ValueError("账号无效")
    return hashlib.sha256(address.rstrip("/").encode()).hexdigest() + "-" + str(uid)


def _renew(address, identity, connection):
    """只允许续期到同一账号。MCP 每次请求重读文件，原子替换不会读到半个令牌。"""
    while True:
        try:
            action = input("终端输入 r 回车续期，输入 x 回车断开本机委托：").strip()
            if action not in ("r", "x"):
                continue
            token = getpass.getpass("粘贴本账号新委托：").strip() if action == "r" else ""
            if action == "r" and (not token or _identity(address, token) != identity):
                raise ValueError
            revoked = False
            if action == "x":
                old = json.loads(connection.read_text("utf8"))["token"]
                try:
                    response = requests.post(address.rstrip("/")+"/api/agent/v1/disconnect",
                                             headers={"Authorization": "Bearer "+old},
                                             timeout=10, allow_redirects=False)
                    revoked = response.status_code in (200, 401)
                except requests.RequestException:
                    # 网关失联仍清除本机凭据，不能把本机断开说成服务端已撤销。
                    revoked = False
            temp = connection.with_suffix(".tmp")
            temp.write_text(json.dumps({"origin":address, "token":token}), encoding="utf8")
            temp.replace(connection)
            print("委托已续期" if token else "委托已失效" if revoked else "仅本机断开，服务端撤销未确认")
        except EOFError:
            return
        except (OSError, ValueError, KeyError, TypeError):
            print("更新失败，请核对委托和账号。")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    modules = root / "ai/node_modules"
    node = modules / "node-win-x64/bin/node.exe"
    cli = modules / "@deepseek-ai/dsh/lib/bin.js"
    if not node.is_file() or not cli.is_file():
        raise SystemExit("请先运行 npm.cmd ci --prefix ai --ignore-scripts")
    runtime = root / "ai/runtime"
    runtime.mkdir(exist_ok=True)
    # 临时目录只包含本轮构建的工作区。独立的 business-home 保存用户配置，不随会话清理。
    staging = tempfile.TemporaryDirectory(prefix="session-", dir=runtime)
    workspace = _prepare(root / "applications", Path(staging.name))
    # Web 版工具由会话预设提供。替换默认预设并限制注册表，不能只关闭宿主 Shell。
    address = dotenv_values(root / "scripts" / ".env", interpolate=False).get("TASKHUB_AI_URL")
    delegation = getpass.getpass("粘贴后台签发的助手委托，直接回车仅使用本地目录：") if address else ""
    session = tempfile.TemporaryDirectory(prefix="enling-")
    connection = Path(session.name) / "connection.json"
    connection.write_text(json.dumps({"origin": address, "token": delegation.strip()}), encoding="utf8")
    plugins = [
        {"id": "persona", "name": "@deepseek-ai/dsh-persona",
         "config": {"prefix": (workspace / "AGENTS.md").read_text("utf8"), "complete": True,
                    "includeRuntimeContext": False}},
        {"id": "tool-registry-native", "name": "@deepseek-ai/dsh-tool-registry-native",
         "config": {"allow": ["skill", "mcp__enling__catalog", "mcp__enling__query", "mcp__enling__draft"]}},
        {"id": "skill-filesystem", "name": "@deepseek-ai/dsh-skill-filesystem",
         "config": {"includeDefaultRoots": False, "customSkillDirs": [str(workspace / ".agents/skills")]}},
        {"id": "tool-skill", "name": "@deepseek-ai/dsh-tool-skill"},
        {"id": "enling-mcp", "name": "@deepseek-ai/dsh-mcp-client",
         "config": {"serverName": "enling", "transport": "stdio", "command": str(node),
                    "args": [str(root / "ai/taskhub.mjs"), str(workspace / "catalog.json"), str(connection)],
                    "failOnStartupError": True}},
    ]
    patches = [{"id": "preset-standard", "config": {"id": "standard", "order": 1, "plugins": plugins}}]
    patches.extend({"id": "preset-" + name, "disabled": True} for name in ("chat", "ptc", "minimal", "cordis"))
    patch = workspace.parent / "enling.yml"
    patch.write_text(json.dumps(patches), encoding="utf8")
    print(f"请在 DSH 中选择项目目录：{workspace}", flush=True)
    env = os.environ.copy()
    try:
        identity = _identity(address, delegation.strip()) if delegation.strip() else None
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit("无法验证委托，请检查网关及账号。") from None
    env["DSH_HOME"] = str(runtime / "users" / identity if identity else workspace.parent / "offline")
    env["PATH"] = str(node.parent) + os.pathsep + env["PATH"]
    # 实际合成配置包含用户覆盖。升级后若预设名称、工具或加载方式变化，先停止再核对。
    command = [node, cli, "--profile", "web", "--patch", patch]
    config = subprocess.run([*command, "--dump-config"], cwd=workspace, env=env,
                            capture_output=True, timeout=60)
    if config.returncode or subprocess.run([node, root / "ai/check-profile.mjs", patch],
                                            input=config.stdout, timeout=30).returncode:
        raise SystemExit("DSH 预检失败，未启动服务")
    # 限定回环地址，避免将带有通用工具的开发界面暴露到企业网络。
    # 官方 CLI 会输出带临时凭据的登录地址。让它直接打开浏览器，避免将原始地址写入日志。
    with staging, session, subprocess.Popen(
        [*command, "--host", "127.0.0.1", "--port", "3080"],
        cwd=workspace, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    ) as server:
        if identity and sys.stdin.isatty():
            threading.Thread(target=_renew, args=(address, identity, connection), daemon=True).start()
        try:
            for line in server.stdout:
                if b"dsh web:" in line:
                    print("DSH 已启动，请使用自动打开的浏览器窗口。", flush=True)
                elif b"token" not in line.lower():
                    print(line.decode("utf8", errors="replace").rstrip())
        except KeyboardInterrupt:
            server.terminate()
        raise SystemExit(server.wait())
