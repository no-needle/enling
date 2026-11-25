"""apps 注册表与 doudian_publish payload 形状（不连外网）。"""

from __future__ import annotations

import pytest

from apps.registry import (
    JOBS,
    JobRegistryError,
    ensure_builtin_jobs_loaded,
    get_job,
    list_jobs,
    run_job,
)


def test_builtin_doudian_publish_registered():
    ensure_builtin_jobs_loaded()
    assert "doudian_publish" in list_jobs()
    assert callable(get_job("doudian_publish"))


def test_unknown_job():
    ensure_builtin_jobs_loaded()
    with pytest.raises(JobRegistryError, match="未知任务"):
        get_job("no_such_job_xyz")


def test_run_job_once_requires_task_params():
    ensure_builtin_jobs_loaded()
    from doudian.publish.auto import AutoPublishError

    with pytest.raises(AutoPublishError, match="task_params"):
        run_job("doudian_publish", {"mode": "once"})


def test_cli_help():
    from apps.doudian_publish import build_parser

    p = build_parser()
    args = p.parse_args(["--task-params-file", "x.json", "--dry-run"])
    assert args.task_params_file == "x.json"
    assert args.dry_run is True
