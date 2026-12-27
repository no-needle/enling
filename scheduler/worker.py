# -*- coding: utf-8 -*-
"""设备 Worker 只领取调度信封，加载任务环境后运行应用并回报结果。"""

from __future__ import annotations

# multiprocessing：用 Windows 支持的 spawn 隔离阻塞的任务调用。
import multiprocessing

# concurrent.futures 只并发监护，实际应用仍由可单独终止的 spawn 子进程执行。
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
# threading 用于将父进程调度日志限制在对应的任务线程内。
import threading

# contextlib 使本机资源在异常、取消及正常结束后都能释放。
from contextlib import contextmanager

# os：DEVICE_ID / SCHEDULER_WAIT_SECONDS。
import os

# sqlite3：处理任务日志暂存不可用的情况。
import sqlite3

# time：取任务失败后短暂退避。
import time

# urlsplit 用于检查备用网关只包含 HTTPS 站点地址，避免向错误路径发送令牌。
from urllib.parse import urlsplit

# typing：摘要。
from typing import Any

# SimpleNamespace：子进程只需要日志暂存路径，不继承父进程的 SQLite 连接。
from types import SimpleNamespace

from common.envload import load_envs
from common.runlog import ensure_run_log, get_logger
from common.taskhub import (
    TaskHubClient,
    TaskHubError,
    normalize_dispatch_envelope,
)
from common.taskhub.lease import (
    LeaseKeeper,
    LeaseLost,
    activate_lease,
    decide_renew,
    renew_interval_seconds,
    renew_failure_is_network,
    reset_lease,
)

from apps.registry import (
    JobRegistryError,
    ensure_builtin_jobs_loaded,
    run_job,
)

from .heartbeat import HeartbeatReporter
from .preview import _start_preview
from .managed_update import UpdateAgent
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


class _WorkerGateway(TaskHubClient):
    """只对调度请求切换线路。两条线路必须指向同一服务，业务提交不参与重试。"""

    def __init__(self, fallback, **kwargs):
        super().__init__(**kwargs)
        # 两个客户端各自固定地址，避免心跳、领单和续租线程互相改写目标。
        self._backup = TaskHubClient(base_url=fallback, token=self.token)
        self._next_backup = False

    def _call(self, method, path, **kwargs):
        primary = super()._call
        backup = self._backup._call
        if path == "/dispatch/next":
            # 长轮询超时可能已产生租约。交给调度主循环退避，下轮换线路，成功后恢复首选。
            try:
                result = (backup if self._next_backup else primary)(method, path, **kwargs)
            except TaskHubError as exc:
                self._next_backup = not self._next_backup and renew_failure_is_network(exc)
                raise
            self._next_backup = False
            return result

        if path not in ("/dispatch/renew", "/dispatch/ack", "/api/heartbeat/device", "/api/heartbeat/rpa"):
            return primary(method, path, **kwargs)
        # 短请求限制单次等待，保留原 run_id。心跳本身定期发送，只补一次避免阻塞下一轮。
        heartbeat = path.startswith("/api/heartbeat/")
        kwargs["timeout"] = min(kwargs.get("timeout") or self.default_timeout, 4 if heartbeat else 8)
        delays = (2,) if heartbeat else (2, 5, 10)
        for index in range(len(delays) + 1):
            try:
                return (backup if index % 2 else primary)(method, path, **kwargs)
            except TaskHubError as exc:
                if index == len(delays) or not renew_failure_is_network(exc):
                    raise
                get_logger("scheduler").warning("步骤:网关 %s 网络异常，%s 秒后切换线路", path, delays[index])
                time.sleep(delays[index])

    def _call_with_retry(self, method, path, *, body=None, attempts=3):
        # 回报已在上层按线路重试，避免与公共客户端的三次重试相乘。
        if path == "/dispatch/ack":
            return self._call(method, path, body=body)
        return super()._call_with_retry(method, path, body=body, attempts=attempts)


def _worker_gateway(**kwargs):
    fallback = os.getenv("TASKHUB_FALLBACK_URL", "").strip().rstrip("/")
    if not fallback:
        return TaskHubClient(**kwargs)
    url = urlsplit(fallback)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.path or url.query or url.fragment:
        raise TaskHubError("TASKHUB_FALLBACK_URL 必须是 HTTPS 站点根地址")
    return _WorkerGateway(fallback, **kwargs)


def _execute_job_child(pipe, job, payload, gateway, task_id, run_id, log_path, packages=()):
    """子进程运行应用，提交前仍直接向网关检查本轮租约。"""
    hub = _worker_gateway(**gateway)

    def check_lease():
        try:
            result = hub.renew_dispatch_lease(task_id, run_id)
        except TaskHubError as exc:
            # 未确认租约时禁止继续提交或把网络异常写成商品资料错误。
            if renew_failure_is_network(exc):
                raise LeaseLost("网关网络异常，无法确认租约，停止写入，请先核对原商品") from exc
            raise
        if not result or not result.get("renewed"):
            raise LeaseLost("任务租约已撤销")

    lease = activate_lease({"renew": check_lease})
    handler = None
    try:
        if log_path:
            try:
                handler = TaskLogHandler(SimpleNamespace(path=log_path), run_id)
                get_logger().addHandler(handler)
            except sqlite3.Error:
                get_logger("scheduler").warning("步骤:子进程任务日志暂存不可用")
        # 环境变量是进程级状态，放到子进程加载，避免其他并发应用继承本任务配置。
        if packages:
            load_envs(*packages)
        ensure_builtin_jobs_loaded()
        pipe.send((True, run_job(job, payload)))
    except Exception as exc:
        pipe.send((False, f"{type(exc).__name__}: {exc}"))
    finally:
        if handler:
            get_logger().removeHandler(handler)
            handler.close()
        reset_lease(lease)
        pipe.close()


# 网关回收租约或旧批次延迟退出时，数据库状态可能先于本机进程变化。
# 本机只有一个 Scheduler，条件变量只保护资源登记，等待时不阻塞其他任务的续租。
_local_condition = threading.Condition()
_local_resources: set[str] = set()


@contextmanager
def _local_slot(job, task_id, renew):
    from apps.collection_jobs import BROWSER_COLLECTORS
    keys = {"task:" + task_id}
    # 与网关的浏览器互斥范围一致。抖店审核走 HTTP，只需防止同一任务重复执行。
    if job in {"doudian_publish", "tmall_publish", "pdd_publish", *BROWSER_COLLECTORS}:
        keys.add("automation_chrome")
    while True:
        with _local_condition:
            if keys.isdisjoint(_local_resources):
                _local_resources.update(keys)
                break
            _local_condition.wait(timeout=1)
        # 新批次在等待旧进程退出时也必须响应撤销，失权后绝不启动业务。
        renew()
    try:
        yield
    finally:
        with _local_condition:
            _local_resources.difference_update(keys)
            _local_condition.notify_all()


def _run_isolated_job(hub, job, payload, task_id, run_id, log_path, renew, packages=()):
    """主进程独立检查租约，失权后结束子进程再继续领单，避免设备被挂死任务占住。"""
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_execute_job_child,
        args=(sender, job, payload, {"base_url": hub.base_url, "token": hub.token},
              task_id, run_id, log_path, packages),
    )
    try:
        renew()
        process.start()
        sender.close()
        while not receiver.poll(2):
            # 网关拒绝续租（取消 / 超最长执行时长 / 租约失效）时立刻失权并杀掉子进程。
            renew()
            if not process.is_alive() and not receiver.poll():
                raise RuntimeError("任务进程未返回结果")
        ok, result = receiver.recv()
        if not ok:
            raise RuntimeError(result)
        return result
    finally:
        # 无论正常返回还是 LeaseLost，都确保子进程退出，父进程才能再 /dispatch/next。
        sender.close()
        receiver.close()
        if process.pid is not None:
            process.join(timeout=0.2)
            if process.is_alive():
                process.terminate()
                process.join()
        process.close()


def process_one_dispatch(
    hub: TaskHubClient,
    raw: dict[str, Any],
    *,
    log: Any = None,
    log_spool: TaskLogSpool | None = None,
    isolate: bool = False,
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
                hub.ack_dispatch_task(tid, ok=False, error=err, run_id=(raw or {}).get("run_id"))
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
    if job == "doudian_publish":
        # 只接受网关领取信封中的能力标记，防止普通业务参数让旧网关丢失审核结果。
        payload = dict(payload)
        payload.pop("_defer_doudian_review", None)
        if raw.get("defer_doudian_review") and raw.get("report_result"):
            payload["_defer_doudian_review"] = True
    pkgs = list(env["env_packages"] or [])
    logger.info(
        "步骤:执行调度任务 task_id=%s job=%s device=%s pkgs=%s",
        task_id or "-",
        job,
        env.get("device_id") or "-",
        pkgs or "-",
    )
    task_log = None
    lease_state = {"until": raw.get("leased_until"), "lost": False, "renew": None}
    run_id = str(raw.get("run_id") or "").strip()
    if job == "feishu_link_split":
        # 只信任领单信封，覆盖外部请求可能夹带的父任务身份。
        payload = {**payload, "_split_lease": {"task_id": task_id, "run_id": run_id}}
    lease_token = activate_lease(lease_state)

    def _renew_lease(*, required=False) -> None:
        """续租。明确失权时 required=True 会抛错，拦住后续写入。"""
        if lease_state.get("lost"):
            if required:
                raise LeaseLost("调度任务已失去租约，停止写入")
            return
        if not task_id or not run_id:
            if required:
                raise LeaseLost("调度任务缺少 run_id，停止写入")
            return
        response = None
        error = None
        try:
            response = hub.renew_dispatch_lease(task_id, run_id)
        except TaskHubError as exc:
            error = exc
        decision = decide_renew(response, error, until=lease_state.get("until"))
        if decision == "extend":
            lease_state["until"] = response["leased_until"]
            return
        if decision == "keep":
            logger.warning(
                "步骤:续租网络失败，租约未到期，继续使用当前租约 task_id=%s",
                task_id,
            )
            return
        lease_state["lost"] = True
        logger.warning("步骤:网关拒绝续租或租约已到期 task_id=%s", task_id)
        if required:
            raise LeaseLost("调度任务已失去租约，停止写入")

    # 提交和回写在业务代码里调用 ensure_lease，转到这次同步续租。
    lease_state["renew"] = lambda: _renew_lease(required=True)

    try:
        if pkgs and not isolate:
            load_envs(*pkgs)
        if log_spool and run_id:
            try:
                task_log = TaskLogHandler(log_spool, run_id)
                if isolate:
                    owner = threading.get_ident()
                    task_log.addFilter(lambda record: record.thread == owner)
                get_logger().addHandler(task_log)
            except sqlite3.Error:
                logger.warning("步骤:任务日志暂存不可用 task_id=%s", task_id)
        logger.info("步骤:开始本次执行 task_id=%s", task_id)
        ensure_builtin_jobs_loaded()
        # 上架经常超过默认 600 秒租约；执行期间续租，避免被回收后双发。
        if (isolate or job == "pdd_publish") and not run_id:
            raise LeaseLost("调度任务缺少 run_id")
        if isolate:
            with _local_slot(job, task_id, lease_state["renew"]):
                result = _run_isolated_job(
                    hub, job, payload, task_id, run_id,
                    log_spool.path if log_spool else None, lease_state["renew"], pkgs,
                )
        else:
            with LeaseKeeper(_renew_lease, interval_sec=renew_interval_seconds()):
                # 非常驻调用保留原执行方式，业务写入前仍会同步核对租约。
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
        reset_lease(lease_token)
        if task_log:
            get_logger().removeHandler(task_log)
            task_log.close()

    if task_id:
        try:
            result_dict = result if isinstance(result, dict) else {}
            report = result_dict.get("report")
            detail = report if isinstance(report, dict) else {}
            reports = result_dict.get("reports")
            # 常驻队列把每条结果放在 reports，单次任务放在 report。
            if (
                not detail
                and isinstance(reports, list)
                and reports
                and all(isinstance(item, dict) and item.get("skipped") for item in reports)
            ):
                detail = {"skipped": True, "skip_reason": "本轮任务均已跳过"}
            published_skip = ok and detail.get("skipped") is True
            dry_run = ok and not published_skip and detail.get("dry_run") is True
            verification = detail.get("verify") or {}
            # ``pdd_pending``：提交结果「不确定、需要人工去查原商品」才算待核验。
            #
            # **只看 ``verify.ok``，不再比对 ``state != "online"``**（2026-12-08 修）。
            #
            # 原来那句 ``state != "online"`` 会把 ``state="submitted"`` 也判成待核验。
            # 而 ``submitted`` 在 ``pdd.goods.verify_published`` 里的含义是：
            # 「商品页是前端壳抓不到内容，但**后台已有素材**（latest_material 非空）」
            # ——这恰恰是「平台已受理、发布流程走完」的正常终态，不是异常。
            #
            # 拿它当待核验的后果：整单明明 ``submitted=True``、``job ok=True``，
            # 恩零里却被标成「已跳过 / 提交结果待核验，请查询原商品，勿重发」。
            #
            # 现在交给 ``verify.ok`` 统一判断：``verify_published`` 内部已经区分了
            # online / pending(allow_pending) / submitted(allow_pending) / offline / unknown，
            # 只有真正判不出来或明确不在线时 ``ok`` 才是 False。
            pdd_pending = job == "pdd_publish" and ok and (
                detail.get("submission_uncertain")
                or (detail.get("submitted") and verification.get("ok") is not True)
            )
            saved_draft = job == "pdd_publish" and ok and detail.get("draft_only") is True
            skipped = published_skip or dry_run or pdd_pending or saved_draft
            if pdd_pending:
                ack_error = "提交结果待核验，请查询原商品，勿重发"
            elif published_skip:
                ack_error = detail.get("skip_reason") or "商品已上架，本次跳过提交"
            elif saved_draft:
                ack_error = "已保存草稿，未正式提交"
            elif dry_run:
                ack_error = "试跑未提交"
            else:
                ack_error = err
            send_result = bool(
                raw.get("report_result") or raw.get("has_downstream") or skipped
            )
            if raw.get("defer_doudian_review") and job == "doudian_publish" and not skipped:
                # 网关只需要审核交接信息，不上传整份素材、表单和运行日志。
                ack_result = {"pending_review": result_dict["pending_review"]} if result_dict.get("pending_review") else {}
                # 直接上架没有下游回执，仍要保留买家可见的链接。只发送业务结果字段。
                if isinstance(report, dict):
                    ack_result["report"] = {key: report[key] for key in (
                        "商品核验", "商品ID", "商品链接", "审核原因"
                    ) if key in report}
            else:
                ack_result = result
            ack = hub.ack_dispatch_task(
                task_id,
                ok=ok,
                skipped=skipped,
                error=ack_error,
                result=ack_result if send_result else None,
                leased_until=lease_state.get("until"),
                run_id=run_id or None,
            )
            if ack and ack.get("status") == "失败":
                ok, err = False, ack.get("error") or "下游生成失败"
            elif ack and ack.get("status") == "执行中":
                ok, err = False, "网关未接受当前执行批次的回报"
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
    client = hub or _worker_gateway()
    from .plugin_agent import PluginAgent
    plugin_agent = PluginAgent(client, did)
    update_agent = UpdateAgent(client, did)
    if update_agent.key:
        # 维护期间需要及时回报预检和重启结果。
        wait = min(wait, 5)
    ensure_builtin_jobs_loaded()
    print(
        f"scheduler 启动中 device_id={did} base={client.base_url} "
        f"（需先开 python -m taskhub_server）",
        flush=True,
    )

    processed = 0
    ok_count = 0
    fail_count = 0
    restart_requested = False

    # 双心跳：设备在线 + RPA(scheduler) 进程存活
    hb = HeartbeatReporter(client, did, log=log)
    try:
        log_spool = TaskLogSpool(client)
    except (OSError, sqlite3.Error):
        log_spool = None
        log.warning("步骤:任务日志暂存不可用")
    # 每个线程只负责一个子进程的租约、日志和结果。最多 8 个同类任务，另留一个上架位置。
    capacity = 9
    pending = set()
    parallel = False
    hb.start()
    preview_stop = _start_preview(client, did)
    try:
        with ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="dispatch") as pool:
            while True:
                for future in tuple(pending):
                    if not future.done():
                        continue
                    pending.remove(future)
                    processed += 1
                    try:
                        succeeded = future.result().get("ok")
                    except Exception:
                        log.exception("步骤:任务监护异常，其他任务继续运行")
                        succeeded = False
                    if succeeded:
                        ok_count += 1
                    else:
                        fail_count += 1

                if max_tasks and processed >= max_tasks:
                    break
                if not pending:
                    try:
                        plugin_agent.poll()
                        if update_agent.poll() is True:
                            # 此时所有任务都已回报，退出循环后依次关闭线程池、心跳和日志。
                            restart_requested = True
                            log.info("步骤:更新已安装，正常退出并等待本机常驻管理器拉起")
                            break
                    except Exception as exc:
                        log.warning("步骤:设备更新检查失败 type=%s", type(exc).__name__)
                        if update_agent.restart_pending:
                            # 磁盘已更新但网关尚未确认重启，旧进程不能再领新任务。
                            time.sleep(2)
                            continue

                # 不提前领取后排队，保证每份租约从领取起就有独立监护。
                if pending and (not parallel or len(pending) >= capacity
                                or (max_tasks and processed + len(pending) >= max_tasks)):
                    wait_futures(pending, return_when=FIRST_COMPLETED)
                    continue
                try:
                    raw = client.take_dispatch_task(did, wait_seconds=0 if pending else wait)
                except TaskHubError as exc:
                    log.warning("步骤:取调度任务失败，稍后重试: %s", exc)
                    time.sleep(min(5.0, max(1.0, wait / 4)))
                    continue

                if not raw:
                    if pending:
                        # 有任务结束就立刻尝试补领，否则定期发现其他应用的新任务。
                        wait_futures(pending, timeout=1, return_when=FIRST_COMPLETED)
                    elif exit_when_empty:
                        break
                    continue

                parallel = raw.get("parallel_dispatch") is True
                pending.add(pool.submit(
                    process_one_dispatch, client, raw, log=log, log_spool=log_spool, isolate=True,
                ))
    finally:
        preview_stop.set()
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
    if restart_requested:
        out["restart_requested"] = True
    log.info(
        "步骤:scheduler 结束 processed=%s ok=%s fail=%s mode=%s",
        processed,
        ok_count,
        fail_count,
        QUEUE_MODE_DISPATCH,
    )
    return out
