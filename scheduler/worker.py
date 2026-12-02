# -*- coding: utf-8 -*-
"""调度 Worker：按网关「队列模式」取任务 → load_envs → run_job → ack。

知识点
------
- 默认 ``dispatch``：按 ``device_id`` 拉任意 job 的调度信封。
- TEMP ``product``：拉旧渠道队列 ``/tasks``（channel+shop），单次走
  ``doudian_publish`` 的 ``mode=loop`` + ``max_tasks=1``（复用飞书构建与 ack）。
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
from common.runlog import ensure_run_log, get_logger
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

# TEMP: product queue mode — remove when /tasks retired
QUEUE_MODE_DISPATCH = "dispatch"
QUEUE_MODE_PRODUCT = "product"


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


def fetch_queue_mode(hub: TaskHubClient, *, log: Any = None) -> dict[str, Any]:
    """从网关读取总览页配置的取数模式。

    TEMP: product queue mode — remove when /tasks retired
    不改 common.taskhub 签名，直接走客户端 ``_call``。
    网关不可达时抛 ``TaskHubError``（由调用方退避重试，避免误回退 dispatch）。
    """
    logger = log or get_logger("scheduler")
    # TaskHubClient._call：拼 BASE_URL + path，自动带 X-Auth-Token
    data = hub._call("GET", "/api/worker/queue-mode")  # noqa: SLF001
    if not isinstance(data, dict):
        logger.warning("步骤:queue-mode 响应非对象，按 dispatch 处理")
        return {
            "mode": QUEUE_MODE_DISPATCH,
            "product_channel": "",
            "product_shop": "",
        }
    mode = str(data.get("mode") or QUEUE_MODE_DISPATCH).strip().lower()
    if mode not in (QUEUE_MODE_DISPATCH, QUEUE_MODE_PRODUCT):
        mode = QUEUE_MODE_DISPATCH
    return {
        "mode": mode,
        "product_channel": str(data.get("product_channel") or "").strip(),
        "product_shop": str(data.get("product_shop") or "").strip(),
    }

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
        "queue": QUEUE_MODE_DISPATCH,
    }


def process_one_product(
    hub: TaskHubClient,
    *,
    channel: str,
    shop: str,
    consumer: str,
    wait_seconds: float,
    log: Any = None,
) -> dict[str, Any]:
    """TEMP: 先 ``take_task``，有单再 ``doudian_publish`` once；空队列不开浏览器。

    渠道队列 ``/tasks/next`` 必须 channel+shop 完全一致才能领到。
    """
    logger = log or get_logger("scheduler")
    logger.info(
        "步骤:渠道队列取一条 channel=%s shop=%s consumer=%s wait=%ss",
        channel,
        shop,
        consumer,
        wait_seconds,
    )
    try:
        task = hub.take_task(
            channel, shop, consumer, wait_seconds=wait_seconds
        )
    except TaskHubError as exc:
        logger.warning("步骤:渠道队列 take_task 失败: %s", exc)
        return {
            "ok": False,
            "empty": False,
            "task_id": "",
            "job": "doudian_publish",
            "error": str(exc),
            "result": None,
            "queue": QUEUE_MODE_PRODUCT,
            "count": 0,
        }

    if not task:
        logger.info(
            "步骤:渠道队列空（请确认总览 channel/shop 与任务完全一致，"
            "当前 channel=%s shop=%s）",
            channel,
            shop,
        )
        return {
            "ok": True,
            "empty": True,
            "task_id": "",
            "job": "doudian_publish",
            "error": "",
            "result": None,
            "queue": QUEUE_MODE_PRODUCT,
            "count": 0,
        }

    tid = str(task.get("task_id") or "").strip()
    logger.info(
        "步骤:渠道队列领到 task_id=%s record_id=%s link_no=%s",
        tid or "-",
        task.get("record_id") or "-",
        task.get("link_no") or "-",
    )

    try:
        load_envs("doudian")
        # 延迟 import：仅 product 模式需要飞书构建
        from doudian.publish.feishu.load import build_task_params_from_queue_task

        task_params = build_task_params_from_queue_task(task)
        ensure_builtin_jobs_loaded()
        result = run_job(
            "doudian_publish",
            {
                "mode": "once",
                "task_params": task_params,
                "shop": shop
                or task_params.get("销售店铺")
                or task_params.get("shop")
                or "",
            },
        )
        ok = _job_ok(result)
        err = ""
        if not ok and isinstance(result, dict):
            blocks: list[str] = []
            if isinstance(result.get("report"), dict):
                blocks = [
                    str(x) for x in (result["report"].get("block") or []) if x
                ]
            err = "; ".join(blocks) or "job ok=false"
        try:
            hub.ack_task(task, ok=ok, error=err if not ok else "")
        except TaskHubError as ack_exc:
            logger.warning("步骤:渠道队列 ack 失败 task_id=%s err=%s", tid, ack_exc)
        return {
            "ok": ok,
            "empty": False,
            "task_id": tid,
            "job": "doudian_publish",
            "error": err,
            "result": result,
            "queue": QUEUE_MODE_PRODUCT,
            "count": 1,
        }
    except Exception as exc:  # noqa: BLE001
        err = f"{type(exc).__name__}: {exc}"
        logger.exception("步骤:渠道队列执行失败 task_id=%s", tid or "-")
        try:
            hub.ack_task(task, ok=False, error=err[:500])
        except TaskHubError as ack_exc:
            logger.warning("步骤:渠道队列失败后 ack 仍失败: %s", ack_exc)
        return {
            "ok": False,
            "empty": False,
            "task_id": tid,
            "job": "doudian_publish",
            "error": err,
            "result": None,
            "queue": QUEUE_MODE_PRODUCT,
            "count": 1,
        }


def run_worker(
    *,
    device_id: str | None = None,
    wait_seconds: float | None = None,
    max_tasks: int = 0,
    exit_when_empty: bool = False,
    hub: TaskHubClient | None = None,
) -> dict[str, Any]:
    """常驻循环：按网关 queue_mode 取调度或渠道任务并执行。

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
    qcfg: dict[str, Any] = {
        "mode": QUEUE_MODE_DISPATCH,
        "product_channel": "",
        "product_shop": "",
    }
    logged_ready = False

    # 双心跳：设备在线 + RPA(scheduler) 进程存活
    hb = HeartbeatReporter(client, did, log=log)
    hb.start()
    try:
        while True:
            if max_tasks and processed >= max_tasks:
                break

            # 每轮刷新一次模式；网关未开则退避，勿误当成 dispatch 空转
            try:
                qcfg = fetch_queue_mode(client, log=log)
            except TaskHubError as exc:
                log.warning(
                    "步骤:连不上网关 %s ，5s 后重试（请先启动 taskhub_server）: %s",
                    client.base_url,
                    exc,
                )
                time.sleep(5.0)
                continue

            mode = qcfg.get("mode") or QUEUE_MODE_DISPATCH
            if not logged_ready:
                logged_ready = True
                log.info(
                    "步骤:scheduler 已连上网关 device_id=%s wait=%ss "
                    "queue_mode=%s channel=%s shop=%s",
                    did,
                    wait,
                    mode,
                    qcfg.get("product_channel") or "-",
                    qcfg.get("product_shop") or "-",
                )

            if mode == QUEUE_MODE_PRODUCT:
                channel = str(qcfg.get("product_channel") or "").strip()
                shop = str(qcfg.get("product_shop") or "").strip()
                if not channel or not shop:
                    log.warning(
                        "步骤:queue_mode=product 但未配置 channel/shop，"
                        "请在总览页保存；稍后重试"
                    )
                    time.sleep(min(5.0, max(1.0, wait / 4)))
                    continue
                summary = process_one_product(
                    client,
                    channel=channel,
                    shop=shop,
                    consumer=did,
                    wait_seconds=wait,
                    log=log,
                )
                if summary.get("empty"):
                    if exit_when_empty:
                        log.info(
                            "步骤:渠道队列空，结束 processed=%s", processed
                        )
                        break
                    log.info(
                        "步骤:渠道队列空，继续轮询 channel=%s shop=%s wait=%ss",
                        channel,
                        shop,
                        wait,
                    )
                    continue
                processed += 1
                if summary.get("ok"):
                    ok_count += 1
                else:
                    fail_count += 1
                continue

            # ---- dispatch（默认）----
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
        "queue_mode": qcfg.get("mode"),
    }
    log.info(
        "步骤:scheduler 结束 processed=%s ok=%s fail=%s mode=%s",
        processed,
        ok_count,
        fail_count,
        qcfg.get("mode"),
    )
    return out
