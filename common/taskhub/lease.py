# -*- coding: utf-8 -*-
"""长任务执行期间按间隔续租。

调度和商品队列默认租约约 600 秒。上架含传图和等待，经常超过这个时间。
本模块在后台线程里调用续租函数，避免任务仍在跑时被打回排队再次领取。

写入前用 ``ensure_lease`` 再确认一次。网关明确拒绝，或网络失败且本地到期时间已过，
记为失权并停止提交、改价和飞书回写。网络失败但到期时间还在，沿用当前租约。
"""

from __future__ import annotations

# contextvars：调度线程记下这轮租约，业务写入时读同一份，手工运行没有租约则放行。
from contextvars import ContextVar

# datetime：把网关的 UTC 到期时间与当前时间按同一格式比较。
from datetime import datetime, timezone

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


class LeaseLost(RuntimeError):
    """这一轮领单凭证已失效，后续平台写入和飞书回写都要停。"""


# 调度线程写入，上架代码在同一线程读。没有激活时表示手工运行，不拦。
_lease_state: ContextVar[dict | None] = ContextVar("taskhub_lease_state", default=None)


def activate_lease(state: dict):
    """把本轮租约字典挂到当前任务。``state["renew"]`` 为写入前的同步续租。"""
    return _lease_state.set(state)


def reset_lease(token) -> None:
    """任务结束时卸下租约，避免下一单误用。"""
    _lease_state.reset(token)


def lease_still_open(until: str | None, *, now: str | None = None) -> bool:
    """本地记下的到期时间是否仍晚于现在。空值视为已经不能证明还在租约内。"""
    text = str(until or "").strip()
    if not text:
        return False
    current = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return text > current


def renew_failure_is_network(exc: BaseException) -> bool:
    """连不上网关或 5xx 视为抖动。4xx 和明确拒绝不是网络抖动。"""
    text = str(exc)
    return "连不上网关" in text or "网关 HTTP 5" in text


def decide_renew(response, error, *, until: str | None, now: str | None = None) -> str:
    """把一次续租结果收成 extend / keep / lost。

    extend：网关确认续上，调用方应改写到期时间。
    keep：请求没到网关，但本地租约还没到期，先别停。
    lost：凭证被拒，或已经到期仍连不上。
    """
    if error is not None:
        if renew_failure_is_network(error) and lease_still_open(until, now=now):
            return "keep"
        return "lost"
    if (
        isinstance(response, dict)
        and response.get("renewed") is True
        and response.get("leased_until")
    ):
        return "extend"
    return "lost"


def ensure_lease() -> None:
    """平台提交、改价、飞书回写之前调用。没有调度租约时直接返回。"""
    state = _lease_state.get()
    if not isinstance(state, dict):
        return
    renew = state.get("renew")
    if callable(renew):
        renew()
        return
    if state.get("lost"):
        raise LeaseLost("调度任务已失去租约，停止写入")
