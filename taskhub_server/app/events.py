# -*- coding: utf-8 -*-
"""进程内事件总线：任务状态变更 → WebSocket 订阅者。

知识点
------
- 同步业务代码里 ``publish``；异步 WS 协程从 ``Queue`` 取事件
- 队列满则丢弃，避免拖垮业务路径
"""

from __future__ import annotations

# asyncio：跨协程队列。
import asyncio

# threading：从同步线程安全地投递到 loop。
import threading

# typing：
from typing import Any


class EventHub:
    """轻量发布订阅。"""

    def __init__(self) -> None:
        self._subs: list[asyncio.Queue[dict[str, Any]]] = []
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, event: dict[str, Any]) -> None:
        """同步可调用；投递到各订阅队列（跨线程走 call_soon_threadsafe）。"""
        with self._lock:
            subs = list(self._subs)
            loop = self._loop

        def _put(q: asyncio.Queue[dict[str, Any]], ev: dict[str, Any]) -> None:
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                try:
                    _ = q.get_nowait()
                    q.put_nowait(ev)
                except Exception:  # noqa: BLE001
                    pass

        for q in subs:
            if loop is not None and loop.is_running():
                try:
                    loop.call_soon_threadsafe(_put, q, event)
                    continue
                except Exception:  # noqa: BLE001
                    pass
            _put(q, event)


_hub = EventHub()


def get_event_hub() -> EventHub:
    return _hub


def publish_task_event(
    *,
    kind: str,
    task: dict[str, Any] | None = None,
    task_id: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    """任务相关事件：``task_updated`` / ``task_deleted`` 等。"""
    payload: dict[str, Any] = {
        "type": kind,
        "task_id": task_id or ((task or {}).get("task_id") or ""),
        "task": task,
    }
    if extra:
        payload.update(extra)
    get_event_hub().publish(payload)
