# -*- coding: utf-8 -*-
"""具体任务应用入口层（与业务库包分离）。

职责
----
- 每个任务一个模块：统一 ``JOB_NAME`` + ``run(payload) -> dict``
- ``registry`` 供后期 24h 调度器按名启动
- 业务实现仍在 ``doudian/`` 等业务库与 ``common.*``；本层只编排与 CLI

用法
----
::

    from apps import run_job
    run_job("doudian_publish", {"task_params": { ...当前商品... }})
"""

from __future__ import annotations

# typing：payload。
from typing import Any

from .jobfile import JobFileError, load_job_file
from .registry import (
    JOBS,
    JobRegistryError,
    ensure_builtin_jobs_loaded,
)
from .registry import get_job as _get_job
from .registry import list_jobs as _list_jobs
from .registry import run_job as _run_job


def get_job(name: str):
    """按名取任务函数；自动加载内置任务。"""
    ensure_builtin_jobs_loaded()
    return _get_job(name)


def list_jobs() -> list[str]:
    """已注册任务名；自动加载内置任务。"""
    ensure_builtin_jobs_loaded()
    return _list_jobs()


def run_job(name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """按名运行；自动加载内置任务。调度器主入口。"""
    ensure_builtin_jobs_loaded()
    return _run_job(name, payload)


__all__ = [
    "JOBS",
    "JobFileError",
    "JobRegistryError",
    "ensure_builtin_jobs_loaded",
    "get_job",
    "list_jobs",
    "load_job_file",
    "run_job",
]
