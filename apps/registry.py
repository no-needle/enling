# -*- coding: utf-8 -*-
"""任务注册表：job_name → run(payload)。

``scheduler`` 常驻进程取到调度消息后：
``run_job(message["job"], message.get("payload") or {})``。

新增任务：在对应 ``apps/xxx.py`` 定义 ``JOB_NAME`` / ``run``，
并在本模块 ``_discover`` 或显式 ``register`` 一次即可。
"""

from __future__ import annotations

# typing：任务回调。
from typing import Any, Callable

JobFn = Callable[[dict[str, Any]], dict[str, Any]]

# 名称 → 可调用；由各 app 模块在 import 时 register。
JOBS: dict[str, JobFn] = {}


class JobRegistryError(KeyError):
    """未知任务名或重复注册。"""


def register(name: str, fn: JobFn, *, replace: bool = False) -> None:
    """注册任务。默认禁止覆盖；同一函数重复 register 视为幂等（兼容 ``-m`` 重载）。"""
    key = (name or "").strip()
    if not key:
        raise JobRegistryError("job name 不能为空")
    if key in JOBS and not replace:
        if JOBS[key] is fn:
            return
        raise JobRegistryError(f"任务已注册: {key}")
    JOBS[key] = fn


def get_job(name: str) -> JobFn:
    key = (name or "").strip()
    if key not in JOBS:
        raise JobRegistryError(
            f"未知任务: {key!r}；已注册: {', '.join(sorted(JOBS)) or '(无)'}"
        )
    return JOBS[key]


def list_jobs() -> list[str]:
    return sorted(JOBS)


def run_job(name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """调度器 / CLI 统一入口；自动挂载本次运行日志（保留见 ``common.runlog``）。"""
    from common.runlog import current_log_path, ensure_run_log, get_logger, summarize_payload

    data = dict(payload or {})
    log_path = ensure_run_log(name)
    log = get_logger("apps.registry")
    log.info("job start name=%s %s", name, summarize_payload(data))
    try:
        result = get_job(name)(data)
    except Exception:
        log.exception("job failed name=%s", name)
        raise
    ok = True if not isinstance(result, dict) else bool(result.get("ok", True))
    log.info(
        "job end name=%s ok=%s log_file=%s",
        name,
        ok,
        current_log_path() or log_path,
    )
    if isinstance(result, dict):
        result.setdefault("log_file", str(log_path))
    return result


def ensure_builtin_jobs_loaded() -> None:
    """导入内置 app 模块以触发 register（避免循环 import 时漏注册）。"""
    # 延迟 import：registry 被 apps/__init__ 引用时，子模块再回挂注册表
    from . import doudian_publish as _doudian_publish  # noqa: F401
    from . import doudian_publish_check as _doudian_publish_check  # noqa: F401
    from . import pdd_publish as _pdd_publish  # noqa: F401
    from .feishu import query_records as _query_records  # noqa: F401
    from .feishu import prepare_product as _prepare_product  # noqa: F401

    from . import tmall_publish as _tmall_publish  # noqa: F401
    # 入口导入时只注册任务，真正执行时才加载快手及数据库依赖。
    from . import kwaixiaodian_video_collect, feishu_kwai_video_sync, feishu_kwai_delivery_check  # noqa: F401

    _ = _doudian_publish
