# -*- coding: utf-8 -*-
"""Scheduler 后台线程：定期上报设备与 RPA 双心跳。

知识点
------
- 设备心跳：主机仍在线（本机 Worker 代报）
- RPA 心跳：``python -m scheduler`` 进程仍在跑
- 间隔：``SCHEDULER_HEARTBEAT_SECONDS``（默认 30）
"""

from __future__ import annotations

# os：读间隔。
import os

# threading：后台 daemon。
import threading

# typing：
from typing import Any

from taskhub_gateway import TaskHubClient, TaskHubError


def _uses_browser(job):
    """读取实际运行版本的资源声明。安装包优先，旧任务始终保留浏览器保护。"""
    from taskhub_sdk import runtime

    return _job_state(job, runtime.active_release)[0]


def _job_state(job, select_release):
    """同一份清单决定浏览器占用与就绪状态，损坏的版本不能阻断整台设备的心跳。"""
    from taskhub_contracts.execution import BROWSER_JOBS
    from taskhub_sdk.policies import _manifest, _ready

    try:
        data = _manifest(job, select_release(job))
        browser = job in BROWSER_JOBS or data.get("capabilities", {}).get("browser", False) is not False
        return browser, _ready(data)
    except (OSError, ValueError, AttributeError, RuntimeError):
        return True, False


def heartbeat_interval_sec() -> float:
    raw = (os.getenv("SCHEDULER_HEARTBEAT_SECONDS") or "").strip()
    if not raw:
        return 30.0
    try:
        return max(5.0, float(raw))
    except ValueError:
        return 30.0


def send_heartbeats(
    hub: TaskHubClient,
    device_id: str,
    *,
    log: Any = None,
) -> None:
    """发送一次设备 + RPA 心跳。"""
    did = (device_id or "").strip()
    hub.heartbeat_device(did, meta={"source": "scheduler"})
    # 仅发送是否就绪，Server 不需要获取飞书或数据库凭据。
    from taskhub_contracts import _SPLIT_JOB

    from taskhub_sdk.registry import ensure_builtin_jobs_loaded, list_jobs
    from taskhub_sdk.runtime import available_jobs, active_release

    ensure_builtin_jobs_loaded()
    jobs, versions = available_jobs(list_jobs())
    states = {job: _job_state(job, active_release) for job in jobs}
    # 旧网关通过 installed_jobs 筛选，因此只发布可领单项。版本列表仍保留未就绪的安装记录。
    ready = [job for job in jobs if states[job][1]]
    hub.heartbeat_rpa(
        did,
        service="scheduler",
        meta={"source": "scheduler", "pid": os.getpid(), "installed_jobs": ready,
              "unready_jobs": [job for job in jobs if not states[job][1]],
              "browser_jobs": [job for job in jobs if states[job][0]],
              "app_versions": versions, "feishu_link_split_ready": _SPLIT_JOB in ready},
    )
    if log is not None:
        log.info("步骤:心跳已上报 device=%s", did)


class HeartbeatReporter:
    """可启停的心跳线程。"""

    def __init__(
        self,
        hub: TaskHubClient,
        device_id: str,
        *,
        interval_sec: float | None = None,
        log: Any = None,
    ) -> None:
        self.hub = hub
        self.device_id = device_id
        self.interval = float(
            interval_sec if interval_sec is not None else heartbeat_interval_sec()
        )
        self.log = log
        self._stop = threading.Event()
        self.ready = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.ready.clear()

        def _loop() -> None:
            # 启动立即上报。首次上报成功前不领单，防止服务端按旧设备规则分配未安装的应用。
            while not self._stop.is_set():
                try:
                    send_heartbeats(self.hub, self.device_id, log=self.log)
                    self.ready.set()
                except TaskHubError as exc:
                    if self.log is not None:
                        self.log.warning("步骤:心跳失败: %s", exc)
                except Exception as exc:  # noqa: BLE001
                    if self.log is not None:
                        self.log.warning("步骤:心跳异常: %s", exc)

                self._stop.wait(self.interval)

        self._thread = threading.Thread(
            target=_loop, name="scheduler-heartbeat", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=timeout)
