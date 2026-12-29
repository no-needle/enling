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

from taskhub_contracts.execution import REQUIRE_RUN_ID, _ack_fields, _execution_payload
from taskhub_core.envload import load_envs
from taskhub_core.runlog import ensure_run_log, get_logger
from taskhub_gateway import (
    TaskHubClient,
    TaskHubError,
    normalize_dispatch_envelope,
)
from taskhub_gateway.lease import (
    LeaseKeeper,
    LeaseLost,
    activate_lease,
    decide_renew,
    renew_interval_seconds,
    renew_failure_is_network,
    reset_lease,
)

from taskhub_sdk.legacy import _signed
from taskhub_sdk.registry import (
    JobRegistryError,
    ensure_builtin_jobs_loaded,
    run_job,
)

from .heartbeat import HeartbeatReporter, _uses_browser, _job_state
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
    # 未知状态和字符串不能当作成功，防止错误触发下游。
    return isinstance(result, dict) and result.get("ok") is True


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
        from taskhub_sdk.policies import _manifest
        from taskhub_core.envload import _application_scope, _app_dir, repo_root
        ensure_builtin_jobs_loaded()
        if _signed(job):
            pipe.send((True, run_job(job, payload)))
        else:
            root = repo_root()
            with _application_scope(_app_dir(root, job, installed=False), _manifest(job, None), root):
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
def _local_slot(job, task_id, renew, *, browser=None):
    keys = {"task:" + task_id}
    # 与网关的浏览器互斥范围一致。抖店审核走 HTTP，只需防止同一任务重复执行。
    if browser is None:
        browser = _uses_browser(job)
    if browser:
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


# None 明确表示选中了源码，不能与尚未选择版本混用。
_UNSELECTED = object()


def _run_isolated_job(hub, job, payload, task_id, run_id, log_path, renew, packages=(), *, release=_UNSELECTED):
    """主进程独立检查租约，失权后结束子进程再继续领单，避免设备被挂死任务占住。"""
    # 独立包优先使用安装时创建的解释器。旧源码应用继续沿用原来的进程和日志协议。
    from taskhub_sdk.runtime import active_release, execute_release

    from taskhub_sdk.policies import _manifest, _ready

    if release is _UNSELECTED:
        release = active_release(job)
    # 心跳后设备配置仍可能发生变化。启动真实业务前复核，禁止在日志中带出具体值。
    if not _ready(_manifest(job, release), packages):
        raise RuntimeError("应用运行配置未就绪，请检查设备配置")
    from taskhub_sdk.local import _execute_selected

    def _installed():
        # 只向已选中的安装进程传递续租参数，避免版本切换后重新选择入口。
        return execute_release(release, payload, renew=renew, packages=packages, log_path=log_path, lease={
            "base_url": hub.base_url, "token": hub.token, "task_id": task_id, "run_id": run_id,
        })

    return _execute_selected(job, release, _installed, lambda: _spawn_source(
        hub, job, payload, task_id, run_id, log_path, renew, packages))


def _spawn_source(hub, job, payload, task_id, run_id, log_path, renew, packages):
    """源码和签名任务沿用设备子进程，租约失效时由父进程停止任务。"""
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
    payload = _execution_payload(job, payload, raw, task_id, run_id)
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
        # 单次调用也遵守设备的安装策略。已安装的应用使用独立解释器和租约，
        # 避免向父进程注入业务配置或绕过安装版本执行仓库源码。
        from taskhub_sdk.runtime import active_release

        # 同一任务只读取一次激活指针，等待资源期间的升级只影响下一次调度。
        release = active_release(job)
        isolate = isolate or os.getenv("TASKHUB_INSTALLED_ONLY") == "1" or release is not None
        if not isolate:
            # 一次性源码调用也要在加载业务配置前检查，避免绕过常驻 Worker 的保护。
            from taskhub_sdk.policies import _manifest, _ready

            config = _manifest(job, None)
            if not _ready(config, pkgs):
                raise RuntimeError("应用运行配置未就绪，请检查设备配置")
            if "entrypoint" in config:
                isolate = True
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
        if (isolate or job in REQUIRE_RUN_ID) and not run_id:
            raise LeaseLost("调度任务缺少 run_id")
        if isolate:
            browser, _ = _job_state(job, lambda _: release)
            with _local_slot(job, task_id, lease_state["renew"], browser=browser):
                result = _run_isolated_job(
                    hub, job, payload, task_id, run_id,
                    log_spool.path if log_spool else None, lease_state["renew"], pkgs, release=release,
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
            skipped, ack_error, ack_result = _ack_fields(job, result, raw, ok, err)
            ack = hub.ack_dispatch_task(
                task_id,
                ok=ok,
                skipped=skipped,
                error=ack_error,
                result=ack_result,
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
    # 纯 SDK 设备不安装签名插件客户端。仅启用同步的设备需要加载分发依赖。
    plugin_agent = None
    if os.getenv("ENLING_PLUGIN_SYNC") == "1" or os.getenv("ENLING_APPLICATION_SYNC") == "1":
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
                        if plugin_agent:
                            plugin_agent.poll()
                            # 轻量执行器不具备独立 Python 环境，完整 Worker 才订阅应用版本。
                            if os.getenv("ENLING_APPLICATION_SYNC") == "1":
                                from .application_agent import _poll_applications
                                _poll_applications(plugin_agent)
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
                # 首次心跳写入应用清单之后，网关才能准确筛选当前设备可执行的节点。
                if not hb.ready.wait(1):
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
