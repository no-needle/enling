"""独立应用按版本定位解释器。父进程保持续租，子进程只用 JSON 传递结果，避免反序列化业务对象。"""

import json  # 编码任务信封和结构化回执。
import os  # 区分 Windows 与 POSIX 的虚拟环境布局。
from pathlib import Path  # 将应用根目录固定到本机配置。
import subprocess  # 启动对应版本的 Python，撤销租约后停止执行。
import tempfile  # 每轮使用单独的回执目录，退出后自动清理。
import time  # 单调时钟用于计算任务超时。
from taskhub_core.envload import repo_root, _system_env, _app_dir  # 子进程沿用设备配置的运行根目录。
from .adapter import _signed

def _execute_selected(key, release, installed, fallback):
    """统一已选版本的执行规则。设备保留租约与进程管理，本地调试保留进程内调用。"""
    if release is not None:
        return installed()
    # 签名应用由独立安装器验证，不允许普通应用在仅安装模式下回退到源码。
    if os.getenv("TASKHUB_INSTALLED_ONLY") == "1" and not _signed(key):
        from taskhub_sdk.registry import JobRegistryError
        raise JobRegistryError(f"未安装应用 {key}")
    return fallback()


def _execute_release(release, payload, *, python, renew=None, lease=None, packages=(), log_path=None, source=False):
    """凭据仅经过标准输入。日志不参与结果解析，异常退出禁止自动重跑。"""
    config = json.loads((release / "app.json").read_text(encoding="utf-8"))
    # 显式 null 只关闭本地固定时限，网关撤销租约依旧终止任务。
    limit = config.get("timeout_seconds", 1800)
    deadline = time.monotonic() + int(limit) if limit is not None else None
    with tempfile.TemporaryDirectory() as tmp:
        result = Path(tmp) / "result.json"
        base = release if source else _app_dir(repo_root(), config["app_id"], installed=True)
        # 旧安装包会自己加载根 .env，只给它专属根目录，禁止访问设备的公共配置。
        runtime = repo_root() if source or config.get("environment_scope") == "application" else base
        runtime.mkdir(parents=True, exist_ok=True)
        envelope = json.dumps({"payload": payload, "lease": lease, "packages": [],
                               "log_path": str(Path(log_path).resolve()) if log_path else None,
                               "root": str(runtime)}).encode()
        if renew:
            renew()
        # -E 和 -s 排除宿主的 Python 搜索路径与用户级依赖，避免误用其他应用的库。
        args = [str(python), "-Es", "-m", "taskhub_sdk.runner", str(result)]
        if source:
            args.append(str(release / "app.json"))
        with subprocess.Popen(args, cwd=release.parents[1] if source else release,
                              env=_system_env(), stdin=subprocess.PIPE) as child:
            try:
                while True:
                    try:
                        child.communicate(envelope, timeout=2)
                        break
                    except subprocess.TimeoutExpired:
                        # communicate 在超时后保留已提交的输入，再次调用时不能重复写入。
                        envelope = None
                        if renew:
                            renew()
                        if deadline is not None and time.monotonic() >= deadline:
                            raise TimeoutError("应用超时，请先核对执行结果")
            finally:
                if child.poll() is None:
                    child.kill()
            if child.returncode or not result.is_file():
                raise RuntimeError("独立应用未正常返回，请先核对执行结果")
            # 旧版应用可能自带旧 SDK，宿主读取结果时再次核对协议。
            from taskhub_sdk.registry import _checked_result
            return _checked_result(json.loads(result.read_text(encoding="utf-8")))
