"""本机更新执行器。后台配置必须与本机目录和重启计划任务白名单一致。"""

# os：读取管理员在本机设置的白名单。
import os
# pathlib：规范化仓库路径。
from pathlib import Path
# re：限制提交标识的格式。
import re
# subprocess：以参数列表运行 Git 和 Windows 计划任务，不经过 shell。
import subprocess


def _deployment_root():
    """部署脚本只允许操作当前源码仓库或安装目录，不能使用调用方工作目录。"""
    root = Path(__file__).resolve().parents[1]
    return root.parents[2] if root.parts[-3:] == ("sdks", "gateway", "src") else root


def _git(root, *args):
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0",
           "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10"}
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, env=env, capture_output=True,
            text=True, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("无法运行 Git，或 Git 操作超时") from None
    if result.returncode:
        raise RuntimeError(f"Git {args[0]} 失败，请检查本机仓库、SSH 和分支状态")
    return result.stdout.strip()


def running_commit():
    """在服务启动时调用，后续磁盘变化不会改变这次进程版本。"""
    try:
        return _git(_deployment_root(), "rev-parse", "HEAD")
    except RuntimeError:
        return ""


def _approved_target(config):
    root = Path(config["path"]).resolve()
    approved = _deployment_root()
    service = os.getenv("TASKHUB_UPDATE_RESTART_TASK", "").strip()
    if os.name != "nt" or root != approved:
        raise RuntimeError("代码目录与本机运行目录不一致")
    if not service:
        raise RuntimeError("本机进程未配置 TASKHUB_UPDATE_RESTART_TASK")
    if config["service"] != service:
        raise RuntimeError("重启计划任务未获本机配置授权")
    _restart(service, query=True)
    remote = _git(root, "remote", "get-url", "origin")
    if not (remote.startswith("ssh://") or re.fullmatch(r"[^\s/@]+@[^\s:]+:[^\s]+", remote)):
        raise RuntimeError("origin 必须使用本机配置的 SSH 远端")
    return root


def _restart(service, *, query):
    args = [str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "schtasks.exe"),
            "/Query" if query else "/Run", "/TN", service]
    try:
        subprocess.run(args, check=True, timeout=15, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("本机重启计划任务不可用或当前服务账号无权启动") from None


def prepare(config, target=None):
    """从固定 origin 分支获取发布版本，仅允许快进。"""
    root = _approved_target(config)
    branch = os.getenv("TASKHUB_UPDATE_BRANCH", "main").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", branch):
        raise RuntimeError("本机更新分支配置无效")
    _git(root, "check-ref-format", "--branch", branch)
    tracked = f"refs/remotes/origin/{branch}"
    _git(root, "fetch", "--no-tags", "origin", f"refs/heads/{branch}:{tracked}")
    target = target or _git(root, "rev-parse", tracked)
    if not re.fullmatch(r"[0-9a-f]{40}", target):
        raise RuntimeError("目标提交格式无效")
    _git(root, "merge-base", "--is-ancestor", "HEAD", target)
    _git(root, "merge-base", "--is-ancestor", target, tracked)
    return target


def apply(config, target):
    """只快进到批准的提交，保留本地配置。"""
    root = _approved_target(config)
    if not re.fullmatch(r"[0-9a-f]{40}", target):
        raise RuntimeError("目标提交格式无效")
    branch = os.getenv("TASKHUB_UPDATE_BRANCH", "main").strip()
    _git(root, "merge-base", "--is-ancestor", target, f"refs/remotes/origin/{branch}")
    # 本地改动可以保留。Git 会拒绝覆盖冲突的修改及未跟踪文件；
    # 显式禁止覆盖被忽略的文件，防止更新影响本机配置。
    _git(root, "merge", "--ff-only", "--no-overwrite-ignore", target)
    if _git(root, "rev-parse", "HEAD") != target:
        raise RuntimeError("本机代码版本与目标提交不一致")


def restart(config):
    """交给本机预先注册的任务重启服务，网页不能下发任意命令。"""
    service = os.getenv("TASKHUB_UPDATE_RESTART_TASK", "").strip()
    if not service or config["service"] != service:
        raise RuntimeError("重启计划任务未获本机配置授权")
    _restart(service, query=False)
