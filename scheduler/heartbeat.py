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

# time：备用。
import time

# typing：
from typing import Any

from common.taskhub import TaskHubClient, TaskHubError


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
    from apps.feishu._split_env import _split_ready

    hub.heartbeat_rpa(
        did,
        service="scheduler",
        meta={"source": "scheduler", "pid": os.getpid(), "feishu_link_split_ready": _split_ready()},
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
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def _loop() -> None:
            # 启动立刻报一次
            try:
                send_heartbeats(self.hub, self.device_id, log=self.log)
            except TaskHubError as exc:
                if self.log is not None:
                    self.log.warning("步骤:心跳失败: %s", exc)
            while not self._stop.wait(self.interval):
                try:
                    send_heartbeats(self.hub, self.device_id, log=self.log)
                except TaskHubError as exc:
                    if self.log is not None:
                        self.log.warning("步骤:心跳失败: %s", exc)
                except Exception as exc:  # noqa: BLE001
                    if self.log is not None:
                        self.log.warning("步骤:心跳异常: %s", exc)

        self._thread = threading.Thread(
            target=_loop, name="scheduler-heartbeat", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=timeout)
