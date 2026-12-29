"""任务注册与按需加载。只从本地清单解析入口，调度消息不能指定 Python 模块。"""

from . import _workspace_root
from .legacy import _signed

# importlib 仅在执行时加载目标模块，避免无关平台缺少依赖导致启动失败。
from importlib import import_module
import logging  # 单份清单损坏时告警，避免影响其余任务的启动。
import json  # 解析部署时随源码提供的任务清单。
from pathlib import Path  # 根据安装位置定位清单，不依赖启动目录。



# typing：任务回调。
from typing import Any, Callable

from .legacy import _plugins

JobFn = Callable[[dict[str, Any]], dict[str, Any]]

# 名称 → 可调用。首次访问按清单加载，也允许在本地调试时绑定入口。
JOBS: dict[str, JobFn] = {}


class JobRegistryError(KeyError):
    """未知任务名或重复注册。"""


def register(name: str, fn: JobFn, *, replace: bool = False) -> None:
    """注册任务。默认禁止覆盖；同一函数重复 register 视为幂等（兼容 ``-m`` 重载）。"""
    key = (name or "").strip()
    if not key:
        raise JobRegistryError("job name 不能为空")
    if _signed(key):
        raise JobRegistryError("签名插件不能注册为源码任务")
    if key in JOBS and not replace:
        if JOBS[key] is fn:
            return
        raise JobRegistryError(f"任务已注册: {key}")
    JOBS[key] = fn


def get_job(name: str) -> JobFn:
    key = (name or "").strip()
    if _signed(key):
        plugins = _plugins()
        if plugins and (plugins.root() / plugins.check(key, plugins.NAME) / "active.json").is_file():
            plugins._checked_plugin(key)
            return lambda payload: plugins.execute(key, payload)
    if key in _modules:
        # 原始回调只在已经进入该应用环境的子进程中使用。
        from taskhub_core import envload
        if envload._APPLICATION is None:
            from .local import run_job as isolated_run
            return lambda payload: isolated_run(key, payload)
        if envload._ACTIVE_JOB != key:
            raise JobRegistryError("不能在当前应用进程加载另一应用")
    if key not in JOBS and key in _modules:
        # 每个应用由自身清单声明一个可调用入口，导入不会触发业务操作。
        module, _, symbol = _modules[key].partition(":")
        loaded = import_module(module)
        if symbol:
            # 新应用只提供可调用入口，无需在模块导入期间回调注册表。
            register(key, getattr(loaded, symbol))
    if key not in JOBS:
        raise JobRegistryError(
            f"未知任务: {key!r}；已注册: {', '.join(sorted(JOBS)) or '(无)'}"
        )
    return JOBS[key]


def list_jobs() -> list[str]:
    plugins = _plugins()
    return sorted(JOBS.keys() | _modules.keys() | set(plugins.installed() if plugins else ()))


def _checked_result(result):
    """统一普通应用与签名应用的回执语义。无效回执不能放行下游或暗示可安全重发。"""
    if not isinstance(result, dict) or type(result.get("ok")) is not bool:
        raise ValueError("应用回执缺少布尔类型 ok，请核验业务结果后再决定是否重试")
    # 进程内与子进程使用同样的 JSON 约束，不在异常中打印原始回执。
    json.dumps(result, allow_nan=False)
    return result


def run_job(name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """调度器 / CLI 统一入口；自动挂载本次运行日志（保留见 ``taskhub_core.runlog``）。"""
    from taskhub_core.runlog import current_log_path, ensure_run_log, get_logger, summarize_payload

    data = dict(payload or {})
    log_path = ensure_run_log(name)
    log = get_logger("taskhub_sdk.registry")
    log.info("job start name=%s %s", name, summarize_payload(data))
    try:
        result = _checked_result(get_job(name)(data))
    except Exception:
        log.exception("job failed name=%s", name)
        raise
    ok = result["ok"]
    log.info(
        "job end name=%s ok=%s log_file=%s",
        name,
        ok,
        current_log_path() or log_path,
    )
    if isinstance(result, dict):
        result.setdefault("log_file", str(log_path))
    return result


_modules: dict[str, str] = {}


def ensure_builtin_jobs_loaded() -> None:
    """只读取独立应用清单，空设备可直接启动。"""
    if _modules:
        return
    root = _workspace_root()
    discovered = {}
    for path in (root / "applications").glob("*/app.json"):
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
            if config.get("delivery") == "signed":
                continue  # 只有通过验签并激活的版本才能参与调度。
            job = path.parent.name
            entry = config["entrypoint"]
            module, symbol = entry.split(":")
            # plugin_ 保留给经过设备签名校验的插件，普通工程不能遮蔽同名插件。
            if (not job.isidentifier() or _signed(job) or job != config["app_id"] or config["protocol_version"] != 1
                    or not symbol.isidentifier() or not module.startswith(f"applications.{job}.")
                    or not root.joinpath(*module.split(".")).with_suffix(".py").is_file()):
                raise ValueError("清单与目录不匹配")
            discovered[job] = entry
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            logging.getLogger(__name__).warning("跳过无效的应用清单 %s", path)
    _modules.update(discovered)
