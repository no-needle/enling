# -*- coding: utf-8 -*-
"""把任务状态变化送给 WebSocket，并可用 Redis Pub/Sub 通知其他进程。

同步业务线程只投递本地队列。Redis 命令由后台协程执行，消息在断线或积压时
可能丢失。订阅恢复后通知浏览器重新查询，任务和租约仍由现有数据库管理。
"""

from __future__ import annotations

# asyncio：管理后台协程、WebSocket 队列和线程安全的事件循环唤醒。
import asyncio

# collections：deque(maxlen=...) 给 Redis 出站缓冲设置固定容量。
from collections import deque

# json：将通知编码为 Redis Pub/Sub 消息，供其他进程还原事件类型和任务 ID。
import json

# logging：记录 Redis 故障类型，避免输出异常中可能出现的连接地址和凭据。
import logging

# threading：Lock 保护同步路由与异步协程间共享的订阅和出站缓冲。
import threading

# typing：标注现有任务快照和同步数据库读取函数的接口。
from typing import Any, Callable

# urllib.parse：对拆分配置中的 Redis 用户名和密码做 URI 百分号编码。
from urllib.parse import quote

# uuid：为当前 Redis 发布者生成独立标识，过滤 Redis 回送给自己的通知。
from uuid import uuid4

from .db import STATUS_QUEUED


_log = logging.getLogger("taskhub_server")
_QUEUE_SIZE = 256
_REDIS_RETRY_SECONDS = 1
_TASK_CHANGE_TYPES = {"task_created", "task_updated", "task_deleted"}
_REDIS_TYPES = _TASK_CHANGE_TYPES | {"task_batch", "task_resync", "queue_changed"}
# 对齐管理端任务表的状态字段。业务参数、错误正文和日志可包含账号密码或令牌。
_WS_TASK_FIELDS = (
    "task_id", "status", "job", "device_id", "device_ids", "executed_device_id", "assign_device", "consumer", "priority",
    "schedule_type", "schedule_expr", "next_run_at", "expires_at",
    "started_at", "finished_at", "duration_sec", "created_at", "updated_at", "output_summary", "output_run_id",
)


def redis_settings(config: dict[str, str | None]) -> tuple[str, str]:
    """运行时和部署检查使用同一个 Redis 地址与通道。"""
    channel = (config.get("TASKHUB_REDIS_CHANNEL") or "").strip() or "taskhub:events:v1"
    # 完整 URI 优先。没有 URI 时沿用旧队列的拆分环境变量。
    url = (config.get("TASKHUB_REDIS_URL") or "").strip() or (config.get("REDIS_URL") or "").strip()
    if url:
        return url, channel
    host = (config.get("REDIS_HOST") or "").strip()
    if not host:
        return "", channel
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    username = quote(config.get("REDIS_USERNAME") or config.get("REDIS_USER") or "", safe="")
    password = quote(config.get("REDIS_PASSWORD") or "", safe="")
    auth = f"{username}:{password}@" if username or password else ""
    port = config.get("REDIS_PORT") or "6379"
    index = config.get("REDIS_DB") or "0"
    return f"redis://{auth}{host}:{port}/{index}", channel


def _open_redis(url: str) -> Any:
    # redis-py：异步客户端借用连接池发布，PubSub 从同一池单独借用订阅连接。
    from redis.asyncio import from_url
    # Redis 默认自动重试规则随版本而异，发布超时后由应用安排刷新，避免重复投递。
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    return from_url(
        url,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=15,
        retry=Retry(NoBackoff(), 0),
    )


def _public_task(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if task is None:
        return None
    public = {field: task[field] for field in _WS_TASK_FIELDS if field in task}
    public["has_error"] = bool(task.get("error"))
    payload = task.get("payload") or {}
    # 编辑或删除下游关联时也发空值，便于浏览器清理旧链接。
    public["payload"] = {
        "upstream_task_id": payload.get("upstream_task_id"),
        "downstream_task_id": payload.get("downstream_task_id"),
    }
    return public


class _RedisEventBridge:
    """后台 Redis 转发，消息只携带来源、类型和数据库任务 ID。"""

    def __init__(
        self,
        client: Any,
        channel: str,
        deliver: Callable[[dict[str, Any]], None],
        load_task: Callable[[str], dict[str, Any] | None],
    ) -> None:
        self._client = client
        self._channel = channel
        self._deliver = deliver
        self._load_task = load_task
        self._origin = uuid4().hex
        self._loop = asyncio.get_running_loop()
        self._lock = threading.Lock()
        self._wake = asyncio.Event()
        self._outgoing: deque[tuple[str, str]] = deque(maxlen=_QUEUE_SIZE)
        self._resync_pending = False
        self._workers = (
            self._loop.create_task(self._publish_loop()),
            self._loop.create_task(self._subscribe_loop()),
        )

    def offer(self, kind: str, task_id: str) -> None:
        """同步路由只在锁内写有限缓冲。积压时丢旧消息并安排一次刷新。"""
        with self._lock:
            needs_wake = not self._outgoing and not self._resync_pending
            if len(self._outgoing) == self._outgoing.maxlen:
                self._resync_pending = True
            self._outgoing.append((kind, task_id))
            if needs_wake:
                # 只在空队列变成有消息时唤醒，避免后台卡顿时堆积回调。
                try:
                    self._loop.call_soon_threadsafe(self._wake.set)
                except RuntimeError:
                    # 进程关停时无需等待已关闭的事件循环。
                    pass

    async def _next_message(self) -> tuple[str, str]:
        while True:
            with self._lock:
                if self._outgoing:
                    return self._outgoing.popleft()
                if self._resync_pending:
                    self._resync_pending = False
                    return "task_resync", ""
                # 与 offer 共用同一把锁，先清除唤醒再等，避免错过刚写入的事件。
                self._wake.clear()
            await self._wake.wait()

    async def _publish_loop(self) -> None:
        failed = False
        while True:
            kind, task_id = await self._next_message()
            message = json.dumps({
                "version": 1, "origin": self._origin, "type": kind, "task_id": task_id,
            })
            try:
                await self._client.publish(self._channel, message)
                failed = False
            except Exception as exc:
                if not failed:
                    _log.warning("Redis 任务通知发送失败（%s）", type(exc).__name__)
                    failed = True
                # 断线期间的旧通知无需逐条追发。恢复后让其他进程重新读取当前状态。
                with self._lock:
                    self._outgoing.clear()
                    self._resync_pending = True
                await asyncio.sleep(_REDIS_RETRY_SECONDS)

    async def _receive(self, data: bytes | str) -> None:
        if not isinstance(data, (bytes, str)) or len(data) > 1024:
            return
        try:
            message = json.loads(data)
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            return
        if not isinstance(message, dict) or message.get("version") != 1:
            return
        origin = message.get("origin")
        kind = message.get("type")
        task_id = message.get("task_id")
        if not isinstance(origin, str) or not origin or origin == self._origin:
            return
        if not isinstance(kind, str) or kind not in _REDIS_TYPES:
            return
        if kind in {"task_resync", "queue_changed"}:
            self._deliver({"type": kind})
            return
        if kind == "task_batch":
            self._deliver({"type": kind, "task_id": "", "task": None})
            return
        if not isinstance(task_id, str) or not task_id or len(task_id) > 128:
            return
        task = None
        if kind != "task_deleted":
            # SQLite/MySQL 读取可能等数据库锁。用线程隔离，同时让关停等本次读取结束。
            lookup = asyncio.create_task(asyncio.to_thread(self._load_task, task_id))
            try:
                task = _public_task(await asyncio.shield(lookup))
            except asyncio.CancelledError:
                await asyncio.gather(lookup, return_exceptions=True)
                raise
            except Exception as exc:
                _log.warning("Redis 任务通知读取失败（%s）", type(exc).__name__)
            if task is None:
                self._deliver({"type": "task_resync"})
                return
        self._deliver({"type": kind, "task_id": task_id, "task": task, "partial": task is not None})

    async def _subscribe_loop(self) -> None:
        failed = False
        subscribed = False
        while True:
            try:
                async with self._client.pubsub() as subscriber:
                    await subscriber.subscribe(self._channel)
                    while True:
                        # 保留订阅确认，包括 Redis 客户端自动重连后的再次确认。
                        message = await subscriber.get_message(timeout=1)
                        if message is None:
                            continue
                        if message["type"] == "subscribe":
                            if not subscribed or failed:
                                _log.info("Redis 任务通知已订阅")
                            subscribed = True
                            failed = False
                            self._deliver({"type": "task_resync"})
                        elif message["type"] == "message":
                            await self._receive(message["data"])
            except Exception as exc:
                if not failed:
                    _log.warning("Redis 任务通知接收失败（%s）", type(exc).__name__)
                    failed = True
                await asyncio.sleep(_REDIS_RETRY_SECONDS)

    async def close(self) -> None:
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        try:
            await self._client.aclose()
        except Exception as exc:
            _log.warning("Redis 任务通知连接关闭失败（%s）", type(exc).__name__)


class EventHub:
    """进程内实时通知及可选的跨进程 Redis 转发。"""

    def __init__(self) -> None:
        self._subs: list[asyncio.Queue[dict[str, Any]]] = []
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._redis: _RedisEventBridge | None = None
        self._queue_generation = 0
        self._queue_waiters: set[asyncio.Future[None]] = set()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def start_redis(
        self,
        url: str,
        channel: str,
        *,
        load_task: Callable[[str], dict[str, Any] | None],
    ) -> None:
        """启动后台发布与订阅；连接失败时仍可提供本地实时通知。"""
        if not url or self._redis is not None:
            return
        try:
            client = _open_redis(url)
        except Exception as exc:
            _log.warning("Redis 任务通知配置不可用（%s）", type(exc).__name__)
            return
        self.bind_loop(asyncio.get_running_loop())
        with self._lock:
            self._redis = _RedisEventBridge(client, channel, self._deliver, load_task)

    async def stop_redis(self) -> None:
        with self._lock:
            bridge = self._redis
            self._redis = None
        if bridge is not None:
            await bridge.close()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=_QUEUE_SIZE)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def queue_generation(self) -> int:
        """在领取查询前取版本，同时覆盖查询结束前已经到达的唤醒。"""
        with self._lock:
            return self._queue_generation

    async def wait_for_queue_change(self, generation: int, timeout: float) -> None:
        """等待队列变更或回查时限；两种情况都由调用方重新查询数据库。"""
        with self._lock:
            if self._queue_generation != generation:
                return
            waiter = asyncio.get_running_loop().create_future()
            self._queue_waiters.add(waiter)
        try:
            await asyncio.wait_for(waiter, timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            with self._lock:
                self._queue_waiters.discard(waiter)

    def _wake_queue_waiters(self) -> None:
        with self._lock:
            self._queue_generation += 1
            waiters = self._queue_waiters
            self._queue_waiters = set()

        def _wake(waiter: asyncio.Future[None]) -> None:
            if not waiter.done():
                waiter.set_result(None)

        for waiter in waiters:
            try:
                waiter.get_loop().call_soon_threadsafe(_wake, waiter)
            except RuntimeError:
                # 等待方随请求循环关停，后续领取会继续使用数据库回查。
                pass

    def _deliver(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        task = event.get("task") or {}
        # 任务入队及批量变更已带通知，直接复用同一个事件唤醒领取方。
        if kind in ("queue_changed", "task_resync", "task_batch") or task.get("status") == STATUS_QUEUED:
            self._wake_queue_waiters()
        if kind == "queue_changed":
            return
        with self._lock:
            subs = list(self._subs)
            loop = self._loop

        def _put() -> None:
            for q in subs:
                if q.full():
                    # 慢客户端丢掉最旧通知，业务线程不等待 WebSocket 发送。
                    q.get_nowait()
                q.put_nowait(event)

        if not subs:
            return
        if loop is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(_put)
                return
            except RuntimeError:
                # 正在退出的循环已经无法再接收回调。
                return
        _put()

    def publish(self, event: dict[str, Any]) -> None:
        """同步业务调用。本地只投递一次，后台发布的 Redis 回声由节点标识过滤。"""
        self._deliver(event)
        kind = event.get("type")
        task_id = event.get("task_id", "")
        with self._lock:
            if self._redis is not None and isinstance(kind, str) and kind in _REDIS_TYPES:
                if kind not in _TASK_CHANGE_TYPES:
                    task_id = ""
                if isinstance(task_id, str) and len(task_id) <= 128:
                    self._redis.offer(kind, task_id)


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
    """向管理端发送脱敏状态变更；批量操作结果仍可从原 HTTP 响应取得。"""
    payload: dict[str, Any] = {
        "type": kind,
        "task_id": task_id or ((task or {}).get("task_id") or ""),
        "task": _public_task(task),
        "partial": task is not None,
    }
    if extra and kind == "task_batch":
        payload["action"] = extra.get("action")
    get_event_hub().publish(payload)
