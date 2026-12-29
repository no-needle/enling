"""给各平台 CLI 和 Python 调用方提供统一选路，已安装版本和 Worker 使用相同的优先级。"""

from . import _workspace_root
from taskhub_runtime.engine import _execute_selected
from .legacy import _signed

import os  # 只安装模式禁止回退到源码。
from functools import partial  # 将已选版本绑定到现有的单参数任务入口。

from taskhub_sdk import registry as source
# 显式再导出历史注册接口，保证平台 CLI 仍能从本模块导入。
from taskhub_sdk.registry import JOBS as JOBS, JobFn, JobRegistryError, ensure_builtin_jobs_loaded, register as register
from taskhub_sdk.runtime import active_release, available_jobs, execute_release


def list_jobs() -> list[str]:
    """旧命令同时列出可执行的安装包和本地源码。"""
    ensure_builtin_jobs_loaded()
    return available_jobs(source.list_jobs())[0]


def get_job(name: str) -> JobFn:
    """只在调用时选版本，避免升级后旧进程永远缓存之前的入口。"""
    key = name.strip()
    release = active_release(key)
    if release:
        return partial(execute_release, release)
    if os.getenv("TASKHUB_INSTALLED_ONLY") == "1" and not _signed(key):
        raise JobRegistryError(f"未安装应用 {key}")
    ensure_builtin_jobs_loaded()
    if key in source._modules:
        return partial(run_job, key)
    if _signed(key):
        return source.get_job(key)
    raise JobRegistryError(f"未找到独立应用清单 {key}")


def run_job(name, payload=None, *, packages=()):
    """安装和源码应用都在独立子进程中运行，任务不能指定额外配置目录。"""
    key = name.strip()
    return _run_selected(key, payload, packages, active_release(key))


def _run_trial(job, payload):
    """按已选版本生成试跑参数，防止安装指针在检查和执行之间被切换。"""
    from .jobfile import JobFileError
    from .policies import _manifest, _trial

    try:
        release = active_release(job)
        flags = _trial(_manifest(job, release))
    except (OSError, RuntimeError, ValueError) as exc:
        raise JobFileError("无法验证当前版本的试跑声明，已停止执行") from exc
    if not flags:
        raise JobFileError("该应用没有通用试跑开关，请使用任务文件")
    return _run_selected(job, {**payload, **flags}, (), release)


def _run_selected(key, payload, packages, release):
    """安装版与源码版共用原来的执行逻辑，单次调用只选一次版本。"""
    return _execute_selected(key, release,
                             lambda: execute_release(release, dict(payload or {}), packages=packages),
                             lambda: _run_source(key, payload, packages))


def _run_source(key, payload, packages):
    """从本地清单启动独立进程，签名应用由自己的隔离运行器处理。"""
    ensure_builtin_jobs_loaded()
    if key in source._modules:
        # 源码应用使用新解释器。环境和模块缓存都不能在不同任务间共享。
        import sys  # 源码沿用当前项目解释器。
        from taskhub_runtime.engine import _execute_release
        from taskhub_core.envload import _app_dir
        base = _app_dir(_workspace_root(), key, installed=False)
        return _execute_release(base, dict(payload or {}), python=sys.executable, source=True)
    if _signed(key):
        return source.run_job(key, payload)
    # 临时 Python 回调没有独立工程和配置归属，不允许借用 Worker 身份执行。
    raise JobRegistryError(f"未找到独立应用清单 {key}")
