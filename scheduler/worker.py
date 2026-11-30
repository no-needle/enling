# -*- coding: utf-8 -*-
"""调度 Worker：取 dispatch 任务 → load_envs → run_job → ack。

知识点
------
- 与 ``doudian_publish`` 的 ``mode=loop``（业务商品队列）不同：本模块按
  ``device_id`` 拉**任意 job** 的调度信封。
- 业务脚本宜用 ``mode=once``；设备常驻循环由本进程承担。
"""

from __future__ import annotations

# os：DEVICE_ID / SCHEDULER_WAIT_SECONDS。
import os

# time：取任务失败后短暂退避。
import time

# typing：摘要。
from typing import Any

from common.envload import load_envs
from common.runlog import get_logger
from common.taskhub import (
    TaskHubClient,
    TaskHubError,
    normalize_dispatch_envelope,
)

from apps.registry import (
    JobRegistryError,
    ensure_builtin_jobs_loaded,
    run_job,
)

from .heartbeat import HeartbeatReporter


def resolve_device_id(explicit: str | None = None) -> str:
    """本机调度身份：参数 > ``DEVICE_ID`` > ``SCHEDULER_DEVICE_ID``。"""
    did = (
        (explicit or "").strip()
        or (os.getenv("DEVICE_ID") or "").strip()
        or (os.getenv("SCHEDULER_DEVICE_ID") or "").strip()
    )
    if not did:
        raise ValueError(
            "未设置设备 ID：请传 --device-id 或在根 .env 写 DEVICE_ID"
        )
    return did


def _job_ok(result: Any) -> bool:
    if not isinstance(result, dict):
        return True
    return bool(result.get("ok", True))


def process_one_dispatch(
    hub: TaskHubClient,
    raw: dict[str, Any],
    *,
    log: Any = None,
) -> dict[str, Any]:
    """处理单条调度消息：规范化 → env → run_job → ack。返回执行摘要。"""
    logger = log or get_logger("scheduler")
    try:
        env = normalize_dispatch_envelope(raw)
    except TaskHubError as exc:
        tid = str((raw or {}).get("task_id") or "").strip()
        err = f"调度消息无效: {exc}"
        logger.error("步骤:规范化失败 %s", err)
        if tid:
            try:
                hub.ack_dispatch_task(tid, ok=False, error=err)
            except TaskHubError as ack_exc:
                logger.warning("步骤:ack失败 task_id=%s err=%s", tid, ack_exc)
        return {"ok": False, "error": err, "task_id": tid, "job": ""}

    task_id = env["task_id"]
    job = env["job"]
    payload = env["payload"]
    pkgs = list(env["env_packages"] or [])
    logger.info(
        "步骤:执行调度任务 task_id=%s job=%s device=%s pkgs=%s",
        task_id or "-",
        job,
        env.get("device_id") or "-",
        pkgs or "-",
    )
    try:
        if pkgs:
            load_envs(*pkgs)
        ensure_builtin_jobs_loaded()
        result = run_job(job, payload)
        ok = _job_ok(result)
        err = ""
        if not ok and isinstance(result, dict):
            blocks = []
            if isinstance(result.get("report"), dict):
                blocks = list(result["report"].get("block") or [])
            if not blocks and isinstance(result.get("reports"), list):
                for r in result["reports"]:
                    if isinstance(r, dict):
                        blocks.extend(r.get("block") or [])
            err = "; ".join(str(x) for x in blocks if x) or "job ok=false"
    except (JobRegistryError, Exception) as exc:  # noqa: BLE001
        ok = False
        result = None
        err = f"{type(exc).__name__}: {exc}"
        logger.exception("步骤:run_job失败 job=%s", job)

    if task_id:
        try:
            hub.ack_dispatch_task(task_id, ok=ok, error=err if not ok else "")
        except TaskHubError as ack_exc:
            logger.warning(
                "步骤:dispatch ack失败 task_id=%s err=%s", task_id, ack_exc
            )
    else:
        logger.warning("步骤:无 task_id，跳过 ack job=%s", job)

    return {
        "ok": ok,
        "task_id": task_id,
        "job": job,
        "error": err,
        "result": result,
    }


def run_worker(
    *,
    device_id: str | None = None,
    wait_seconds: float | None = None,
    max_tasks: int = 0,
    exit_when_empty: bool = False,
    hub: TaskHubClient | None = None,
) -> dict[str, Any]:
    """常驻循环：按 device 取调度任务并执行。

    :param max_tasks: 0=不限制；>0 处理满条数后返回
    :param exit_when_empty: True 时空队列结束；默认继续轮询
    """
    did = resolve_device_id(device_id)
    wait = float(
        wait_seconds
        if wait_seconds is not None
        else (os.getenv("SCHEDULER_WAIT_SECONDS") or "20")
    )
    log = get_logger("scheduler")
    client = hub or TaskHubClient()
    ensure_builtin_jobs_loaded()

    processed = 0
    ok_count = 0
    fail_count = 0
    log.info(
        "步骤:scheduler 启动 device_id=%s wait=%ss max_tasks=%s exit_when_empty=%s",
        did,
        wait,
        max_tasks,
        exit_when_empty,
    )

    # 双心跳：设备在线 + RPA(scheduler) 进程存活
    hb = HeartbeatReporter(client, did, log=log)
    hb.start()
    try:
        while True:
            if max_tasks and processed >= max_tasks:
                break
            try:
                raw = client.take_dispatch_task(did, wait_seconds=wait)
            except TaskHubError as exc:
                log.warning("步骤:取调度任务失败，稍后重试: %s", exc)
                time.sleep(min(5.0, max(1.0, wait / 4)))
                continue

            if not raw:
                if exit_when_empty:
                    log.info("步骤:调度队列空，结束 processed=%s", processed)
                    break
                log.info(
                    "步骤:调度队列空，继续轮询 device=%s wait=%ss", did, wait
                )
                continue

            summary = process_one_dispatch(client, raw, log=log)
            processed += 1
            if summary.get("ok"):
                ok_count += 1
            else:
                fail_count += 1
    finally:
        hb.stop()

    out = {
        "device_id": did,
        "processed": processed,
        "ok_count": ok_count,
        "fail_count": fail_count,
    }
    log.info(
        "步骤:scheduler 结束 processed=%s ok=%s fail=%s",
        processed,
        ok_count,
        fail_count,
    )
    return out
