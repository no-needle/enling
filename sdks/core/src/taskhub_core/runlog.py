# -*- coding: utf-8 -*-
"""应用运行日志：每次运行落盘，按 mtime 保留有限时长。

约定
----
- 目录：``APP_LOG_DIR``（默认仓库根 ``logs/``）/ ``{app_name}/`` / ``{时间}_{pid}.log``
- 保留：``APP_LOG_RETENTION_HOURS``（默认 48）；每次 ``ensure_run_log`` 时清理过期文件
- 用法：``taskhub_sdk.local.run_job`` 自动挂载；业务里 ``get_logger(__name__)`` 打关键步骤

标准库
------
- logging：标准日志；FileHandler + 可选控制台
- os / time / pathlib：路径、保留时长、文件名
"""

from __future__ import annotations

# logging：应用运行日志。
import logging
from contextlib import contextmanager  # 离开源码任务时恢复外层日志文件。
from threading import RLock  # 环境和日志是进程资源，串行化源码入口并允许同线程嵌套。

# os：读 APP_LOG_*；getpid。
import os

# re：清洗 app 名作目录名。
import re

# time：保留时长与文件名时间戳。
import time

# Path：日志根与文件。
from pathlib import Path

# typing：上下文。
from typing import Any

from .envload import repo_root

DEFAULT_RETENTION_HOURS = 48
_ROOT_LOGGER_NAME = "app"
_SAFE_APP = re.compile(r"[^A-Za-z0-9_.-]+")

# 当前进程内一次运行上下文（同 app 重复 ensure 复用，避免双 Handler）。
_current_app: str | None = None
_current_log_path: Path | None = None


def retention_hours() -> float:
    raw = (os.getenv("APP_LOG_RETENTION_HOURS") or "").strip()
    if not raw:
        return float(DEFAULT_RETENTION_HOURS)
    try:
        return max(0.0, float(raw))
    except ValueError:
        return float(DEFAULT_RETENTION_HOURS)


def log_root() -> Path:
    """日志根目录：环境变量或仓库根 ``logs/``。"""
    env = (os.getenv("APP_LOG_DIR") or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (repo_root() / "logs").resolve()


def _safe_app_name(app_name: str) -> str:
    name = _SAFE_APP.sub("_", (app_name or "").strip()) or "app"
    return name[:80]


def cleanup_expired_logs(
    *,
    root: Path | None = None,
    max_age_hours: float | None = None,
) -> int:
    """删除超过保留时长的 ``*.log``；返回删除个数。"""
    base = root or log_root()
    hours = retention_hours() if max_age_hours is None else max(0.0, float(max_age_hours))
    if hours <= 0 or not base.is_dir():
        return 0
    cutoff = time.time() - hours * 3600
    removed = 0
    for path in base.rglob("*.log"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def get_logger(name: str | None = None) -> logging.Logger:
    """取应用日志器；未 ensure 时仍可用（仅继承 root 配置）。"""
    if name:
        return logging.getLogger(f"{_ROOT_LOGGER_NAME}.{name}")
    return logging.getLogger(_ROOT_LOGGER_NAME)


def current_log_path() -> Path | None:
    return _current_log_path


def ensure_run_log(
    app_name: str,
    *,
    also_console: bool = True,
    level: int | str = logging.INFO,
) -> Path:
    """为本次应用运行准备日志文件；同进程同 app 重复调用则复用。

    返回当前 run 的日志文件路径。
    """
    global _current_app, _current_log_path

    safe = _safe_app_name(app_name)
    if _current_app == safe and _current_log_path is not None:
        return _current_log_path

    cleanup_expired_logs()

    day_dir = log_root() / safe
    day_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    path = day_dir / f"{stamp}_{os.getpid()}_{time.time_ns()}.log"

    root = logging.getLogger(_ROOT_LOGGER_NAME)
    # 保留跨任务挂载的 Handler（如 scheduler 的 TaskLogHandler）。
    # 否则 run_job → ensure_run_log 一清 handlers，管理端运行日志就只剩「开始执行」一行。
    preserved = [
        h for h in list(root.handlers) if getattr(h, "preserve_on_reset", False)
    ]
    root.handlers.clear()
    root.setLevel(level if isinstance(level, int) else getattr(logging, str(level).upper(), logging.INFO))
    root.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)

    if also_console:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)

    for handler in preserved:
        root.addHandler(handler)

    _current_app = safe
    _current_log_path = path
    root.info("run_log ready app=%s path=%s retention_h=%s", safe, path, retention_hours())
    return path


_source_lock = RLock()


@contextmanager
def _source_scope():
    """只在同进程源码运行期间切换日志，退出或异常时均恢复原上下文。"""
    global _current_app, _current_log_path
    with _source_lock:
        root = logging.getLogger(_ROOT_LOGGER_NAME)
        saved = (_current_app, _current_log_path, root.level, root.propagate)
        original = root.handlers[:]
        root.handlers[:] = [h for h in original if getattr(h, "preserve_on_reset", False)]
        _current_app = _current_log_path = None
        try:
            yield
        finally:
            active = root.handlers[:]
            root.handlers[:] = original
            _current_app, _current_log_path, root.level, root.propagate = saved
            root.setLevel(root.level)
            for handler in active:
                if handler not in original and isinstance(handler, logging.FileHandler):
                    handler.close()


def reset_run_log_for_tests() -> None:
    """单测用：清掉进程内运行上下文与 Handler。"""
    global _current_app, _current_log_path
    root = logging.getLogger(_ROOT_LOGGER_NAME)
    root.handlers.clear()
    _current_app = None
    _current_log_path = None


def summarize_payload(payload: dict[str, Any] | None, *, limit: int = 12) -> str:
    """日志用：只打顶层键，避免整包 task_params / token。"""
    if not payload:
        return "{}"
    keys = sorted(str(k) for k in payload.keys())
    head = keys[:limit]
    extra = len(keys) - len(head)
    bits = [f"keys={head}"]
    for k in ("记录id", "record_id", "链接编号", "mode", "job"):
        # 业务标识可能包含客户信息，摘要只报告字段存在，拒绝展开嵌套数据。
        if k in payload and payload[k] not in (None, ""):
            value = payload[k]
            if k == "mode" and isinstance(value, str) and value in ("once", "preview", "dry_run"):
                bits.append(f"mode={value!r}")
            else:
                bits.append(f"{k}=***")
    if extra > 0:
        bits.append(f"+{extra}_keys")
    return " ".join(bits)
