# -*- coding: utf-8 -*-
"""设备 Worker 只领取调度信封，加载任务环境后运行应用并回报结果。"""

from __future__ import annotations

# os：DEVICE_ID / SCHEDULER_WAIT_SECONDS。
import os

# sqlite3：处理任务日志暂存不可用的情况。
import sqlite3

# time：取任务失败后短暂退避。
import time

# typing：摘要。
from typing import Any

from common.envload import load_envs
from common.runlog import ensure_run_log, get_logger
from common.taskhub import (
    TaskHubClient,
    TaskHubError,
    normalize_dispatch_envelope,
)
from common.taskhub.lease import LeaseKeeper, renew_interval_seconds

from apps.registry import (
    JobRegistryError,
    ensure_builtin_jobs_loaded,
    run_job,
)

from .heartbeat import HeartbeatReporter
from .task_logs import TaskLogHandler, TaskLogSpool

QUEUE_MODE_DISPATCH = "dispatch"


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
    log_spool: TaskLogSpool | None = None,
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
    # 领取本机 device 写入 payload，供抖店/天猫/拼多多按 login_device_ids 选账号。
    # 多设备路由信封里的首选设备可能不是本次 consumer，以实际领取设备为准。
    consumer = raw.get("consumer") or env.get("device_id")
    if consumer:
        payload = {**payload, "_worker_device_id": consumer}
    pkgs = list(env["env_packages"] or [])
    logger.info(
        "步骤:执行调度任务 task_id=%s job=%s device=%s pkgs=%s",
        task_id or "-",
        job,
        env.get("device_id") or "-",
        pkgs or "-",
    )
    task_log = None
    lease_state = {"until": raw.get("leased_until")}
    run_id = str(raw.get("run_id") or "").strip()

    def _renew_lease() -> None:
        if not task_id or not run_id:
            return
        try:
            renewed = hub.renew_dispatch_lease(task_id, run_id)
        except TaskHubError as exc:
            logger.warning("步骤:续租失败 task_id=%s err=%s", task_id, exc)
            return
        if isinstance(renewed, dict) and renewed.get("leased_until"):
            lease_state["until"] = renewed["leased_until"]

    try:
        if pkgs:
            load_envs(*pkgs)
        if log_spool and run_id:
            try:
                task_log = TaskLogHandler(log_spool, run_id)
                get_logger().addHandler(task_log)
            except sqlite3.Error:
                logger.warning("步骤:任务日志暂存不可用 task_id=%s", task_id)
        logger.info("步骤:开始本次执行 task_id=%s", task_id)
        ensure_builtin_jobs_loaded()
        # 上架经常超过默认 600 秒租约；执行期间续租，避免被回收后双发。
        with LeaseKeeper(_renew_lease, interval_sec=renew_interval_seconds()):
            result = run_job(job, payload)
        ok = _job_ok(result)
        err = ""
        if not ok and isinstance(result, dict):
            blocks = []
            if isinstance(result.get("report"), dict):
                blocks = list(result["report"].get("block") or [])
            if not blocks and isinstance(result.get("reports"), list):
                for item in result["reports"]:
                    if isinstance(item, dict):
                        blocks.extend(item.get("block") or [])
            err = "; ".join(str(x) for x in blocks if x) or "job ok=false"
    except (JobRegistryError, Exception) as exc:  # noqa: BLE001
        ok = False
        result = None
        err = f"{type(exc).__name__}: {exc}"
        logger.exception("步骤:run_job失败 job=%s", job)
    finally:
        if task_log:
            get_logger().removeHandler(task_log)
            task_log.close()

    if task_id:
        try:
            report = result.get("report") if isinstance(result, dict) else None
            detail = report if isinstance(report, dict) else {}
            published_skip = ok and detail.get("skipped") is True
            dry_run = ok and not published_skip and detail.get("dry_run") is True
            skipped = published_skip or dry_run
            if published_skip:
                ack_error = "商品已上架，本次跳过提交"
            elif dry_run:
                ack_error = "试跑未提交"
            else:
                ack_error = err
            send_result = bool(
                raw.get("report_result") or raw.get("has_downstream") or skipped
            )
            ack = hub.ack_dispatch_task(
                task_id,
                ok=ok,
                skipped=skipped,
                error=ack_error,
                result=result if send_result else None,
                leased_until=lease_state.get("until"),
                run_id=run_id or None,
            )
            if ack and ack.get("status") == "失败":
                ok, err = False, ack.get("error") or "下游生成失败"
        except TaskHubError as ack_exc:
            logger.error(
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
        "queue": QUEUE_MODE_DISPATCH,
    }


def run_worker(
    *,
    device_id: str | None = None,
    wait_seconds: float | None = None,
    max_tasks: int = 0,
    exit_when_empty: bool = False,
    hub: TaskHubClient | None = None,
) -> dict[str, Any]:
    """常驻循环：从任务队列领取调度任务并执行。

    :param max_tasks: 0=不限制；>0 处理满条数后返回
    :param exit_when_empty: True 时空队列结束；默认继续轮询
    """
    did = resolve_device_id(device_id)
    wait = float(
        wait_seconds
        if wait_seconds is not None
        else (os.getenv("SCHEDULER_WAIT_SECONDS") or "20")
    )
    # 挂控制台+文件日志，避免「看起来没输出」
    ensure_run_log("scheduler")
    log = get_logger("scheduler")
    client = hub or TaskHubClient()
    ensure_builtin_jobs_loaded()
    print(
        f"scheduler 启动中 device_id={did} base={client.base_url} "
        f"（需先开 python -m taskhub_server）",
        flush=True,
    )

    processed = 0
    ok_count = 0
    fail_count = 0

    # 双心跳：设备在线 + RPA(scheduler) 进程存活
    hb = HeartbeatReporter(client, did, log=log)
    try:
        log_spool = TaskLogSpool(client)
    except (OSError, sqlite3.Error):
        log_spool = None
        log.warning("步骤:任务日志暂存不可用")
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

            summary = process_one_dispatch(client, raw, log=log, log_spool=log_spool)
            processed += 1
            if summary.get("ok"):
                ok_count += 1
            else:
                fail_count += 1
    finally:
        hb.stop()
        if log_spool:
            log_spool.close()

    out = {
        "device_id": did,
        "processed": processed,
        "ok_count": ok_count,
        "fail_count": fail_count,
        "queue_mode": QUEUE_MODE_DISPATCH,
    }
    log.info(
        "步骤:scheduler 结束 processed=%s ok=%s fail=%s mode=%s",
        processed,
        ok_count,
        fail_count,
        QUEUE_MODE_DISPATCH,
    )
    return out
