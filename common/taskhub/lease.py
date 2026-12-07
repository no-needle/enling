# -*- coding: utf-8 -*-
"""长任务执行期间按间隔续租。

调度和商品队列默认租约约 600 秒。上架含传图和等待，经常超过这个时间。
本模块在后台线程里调用续租函数，避免任务仍在跑时被打回排队再次领取。
"""

from __future__ import annotations

# os：与网关共用 TASKHUB_LEASE_SECONDS，续租间隔取租约的三分之一。
import os

# threading：续租不挡住上架主流程。
import threading


def renew_interval_seconds() -> float:
    """续租间隔。租约至少 30 秒，间隔不短于 15 秒。"""
    raw = (os.getenv("TASKHUB_LEASE_SECONDS") or "600").strip()
    try:
        seconds = max(30, int(float(raw)))
    except ValueError:
        seconds = 600
    return max(15.0, seconds / 3)


class LeaseKeeper:
    """进入 with 后按间隔调用 renew，离开时停止线程。"""

    def __init__(self, renew, *, interval_sec: float | None = None) -> None:
        self._renew = renew
        self._interval = max(5.0, float(interval_sec if interval_sec is not None else renew_interval_seconds()))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "LeaseKeeper":
        def loop() -> None:
            while not self._stop.wait(self._interval):
                self._renew()

        self._thread = threading.Thread(target=loop, name="lease-keeper", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        return False
