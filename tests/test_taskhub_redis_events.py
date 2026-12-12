# -*- coding: utf-8 -*-
"""验证 Redis 通知桥的跨进程投递、脱敏和断线恢复。

用本地内存模拟 Redis 的订阅确认、回声与断线。测试仍通过同步发布入口，覆盖
真实 HTTP 路由线程与 asyncio WebSocket 循环之间的投递边界。
"""

# asyncio：以 asyncio.run 启动后台桥，并用 wait_for 为测试中的等待设置上限。
import asyncio

# json：检查桥实际提交给 Redis 的序列化信封。
import json

# threading：验证远端数据库查询交给独立线程，避免堵塞 WebSocket 事件循环。
import threading

# unittest.mock：记录验收命令实际发送的 Redis 操作，测试无需连接生产实例。
from unittest.mock import AsyncMock, MagicMock

from taskhub_server import check_redis
from taskhub_server.app import events


class _Broker:
    """最小 Redis 替身，模拟同一频道也会回送给消息的发布方。"""

    def __init__(self) -> None:
        self.online = True
        self.subscribers = {}
        self.sent = []
        self.publish_failed = asyncio.Event()
        self.resync_sent = asyncio.Event()

    def disconnect(self) -> None:
        self.online = False
        for (_, queue) in self.subscribers.values():
            queue.put_nowait(ConnectionError("连接细节不应出现在日志中"))

    def broadcast(self, channel, data) -> None:
        for selected, queue in self.subscribers.values():
            if selected == channel:
                queue.put_nowait({"type": "message", "data": data})


class _Client:
    def __init__(self, broker) -> None:
        self.broker = broker
        self.closed = False

    async def publish(self, channel, data) -> None:
        if not self.broker.online:
            self.broker.publish_failed.set()
            raise ConnectionError("连接细节不应出现在日志中")
        message = json.loads(data)
        self.broker.sent.append((channel, message))
        self.broker.broadcast(channel, data)
        if message["type"] == "task_resync":
            self.broker.resync_sent.set()

    def pubsub(self):
        return _Subscription(self.broker)

    async def aclose(self) -> None:
        self.closed = True


class _Subscription:
    def __init__(self, broker) -> None:
        self.broker = broker
        self.queue = asyncio.Queue()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args) -> None:
        self.broker.subscribers.pop(self, None)

    async def subscribe(self, channel) -> None:
        if not self.broker.online:
            raise ConnectionError("连接细节不应出现在日志中")
        self.broker.subscribers[self] = channel, self.queue
        self.queue.put_nowait({"type": "subscribe"})

    async def get_message(self, *, timeout):
        message = await self.queue.get()
        if isinstance(message, Exception):
            raise message
        return message


async def _event(queue):
    return await asyncio.wait_for(queue.get(), timeout=2)


async def _start(hub, load_task):
    queue = hub.subscribe()
    await hub.start_redis("redis://unused", "taskhub-events-test", load_task=load_task)
    # Redis 的 SUBSCRIBE 回执到达后，其他发布方才可以向此订阅者投递。
    assert (await _event(queue))["type"] == "task_resync"
    return queue


def test_deployment_probe_checks_configured_channel_without_publishing(monkeypatch, capsys):
    url = "redis://:test-only@redis-copy:6379/0"
    channel = "taskhub:prod:events:v1"
    subscriber = AsyncMock()
    subscriber.get_message.return_value = {"type": "subscribe", "channel": channel.encode()}
    client = MagicMock(ping=AsyncMock(return_value=True), aclose=AsyncMock())
    client.pubsub.return_value.__aenter__.return_value = subscriber
    open_client = MagicMock(return_value=client)
    monkeypatch.setattr(check_redis, "_open_redis", open_client)
    monkeypatch.setattr(check_redis, "server_config", lambda: {
        "TASKHUB_REDIS_URL": url,
        "REDIS_URL": "redis://ignored",
        "TASKHUB_REDIS_CHANNEL": channel,
    })

    assert check_redis.main() == 0
    open_client.assert_called_once_with(url)
    subscriber.subscribe.assert_awaited_once_with(channel)
    subscriber.unsubscribe.assert_awaited_once_with(channel)
    client.aclose.assert_awaited_once()
    client.publish.assert_not_called()
    assert "检查通过" in capsys.readouterr().out

    client.ping.side_effect = ConnectionError(url)
    assert check_redis.main() == 1
    error = capsys.readouterr().err
    assert "ConnectionError" in error and url not in error


def test_redis_reloads_sanitized_snapshot_and_skips_own_echo(monkeypatch):
    async def scenario():
        broker = _Broker()
        clients = [_Client(broker), _Client(broker)]
        client_iterator = iter(clients)
        monkeypatch.setattr(events, "_open_redis", lambda url: next(client_iterator))
        source, remote = events.EventHub(), events.EventHub()
        monkeypatch.setattr(events, "_hub", source)
        source_task = {
            "task_id": "dispatch-existing",
            "status": "排队中",
            "error": "private upstream error",
            "payload": {
                "shop_info": {"password": "private-password"},
                "upstream_task_id": "dispatch-parent",
            },
        }
        loop_thread = threading.get_ident()

        def load_remote(task_id):
            assert threading.get_ident() != loop_thread
            assert task_id == source_task["task_id"]
            # 模拟另一个 Server 从数据库读到更晚的提交。
            return {**source_task, "status": "执行中"}

        try:
            local_queue = await _start(source, lambda _: None)
            remote_queue = await _start(remote, load_remote)
            local_generation = source.queue_generation()
            remote_generation = remote.queue_generation()
            await asyncio.to_thread(events.publish_task_event, kind="task_updated", task=source_task)
            local_event, remote_event = await asyncio.gather(_event(local_queue), _event(remote_queue))
            assert local_event["task"]["status"] == "排队中"
            assert remote_event["task"]["status"] == "执行中"
            for event in (local_event, remote_event):
                assert event["partial"] is True
                assert event["task"]["payload"] == {
                    "upstream_task_id": "dispatch-parent",
                    "downstream_task_id": None,
                }
                assert "error" not in event["task"]
                assert event["task"]["has_error"] is True
            assert len(broker.sent) == 1
            assert broker.sent[0][0] == "taskhub-events-test"
            assert set(broker.sent[0][1]) == {"version", "origin", "type", "task_id"}
            assert broker.sent[0][1]["task_id"] == source_task["task_id"]
            assert source.queue_generation() == local_generation + 1
            # 远端已经看到任务被领取，当前快照不会再次唤醒等待者。
            assert remote.queue_generation() == remote_generation
            assert local_queue.empty()
            assert remote_queue.empty()

            # Redis 只接收约定的事件版本和类型。垃圾数据不能触发数据库读取或 WS 发送。
            broker.broadcast("taskhub-events-test", b"invalid json")
            broker.broadcast("taskhub-events-test", '{"version":1,"origin":"external","type":[]}')
            await asyncio.to_thread(events.publish_task_event, kind="task_deleted", task_id=source_task["task_id"])
            assert (await _event(local_queue))["type"] == "task_deleted"
            assert (await _event(remote_queue))["type"] == "task_deleted"
            await asyncio.to_thread(events.publish_task_event, kind="task_batch", extra={"action": "resume"})
            assert (await _event(local_queue))["type"] == "task_batch"
            assert (await _event(remote_queue))["type"] == "task_batch"
            assert source.queue_generation() == local_generation + 2
            assert remote.queue_generation() == remote_generation + 1
        finally:
            await source.stop_redis()
            await remote.stop_redis()
        assert all(client.closed for client in clients)
        assert not broker.subscribers

    asyncio.run(scenario())


def test_redis_outage_keeps_local_events_and_resyncs_after_reconnect(monkeypatch, caplog):
    async def scenario():
        broker = _Broker()
        monkeypatch.setattr(events, "_open_redis", lambda url: _Client(broker))
        monkeypatch.setattr(events, "_REDIS_RETRY_SECONDS", 0.02)
        source, remote = events.EventHub(), events.EventHub()
        try:
            local_queue = await _start(source, lambda _: None)
            remote_queue = await _start(remote, lambda _: None)
            broker.disconnect()
            await asyncio.to_thread(source.publish, {"type": "task_deleted", "task_id": "first"})
            assert (await _event(local_queue))["task_id"] == "first"
            await asyncio.wait_for(broker.publish_failed.wait(), timeout=2)
            assert remote_queue.empty()

            broker.online = True
            assert (await _event(remote_queue))["type"] == "task_resync"
            await asyncio.wait_for(broker.resync_sent.wait(), timeout=2)
            await asyncio.to_thread(source.publish, {"type": "task_deleted", "task_id": "second"})
            message = await _event(remote_queue)
            if message["type"] == "task_resync":
                message = await _event(remote_queue)
            assert message["task_id"] == "second"
            assert [message["type"] for _, message in broker.sent] == ["task_resync", "task_deleted"]
        finally:
            await source.stop_redis()
            await remote.stop_redis()

    asyncio.run(scenario())
    assert "Redis 任务通知发送失败（ConnectionError）" in caplog.text
    assert "连接细节不应出现在日志中" not in caplog.text


def test_redis_outbound_queue_is_bounded_and_emits_resync(monkeypatch):
    async def scenario():
        broker = _Broker()
        monkeypatch.setattr(events, "_open_redis", lambda url: _Client(broker))
        monkeypatch.setattr(events, "_QUEUE_SIZE", 4)
        source = events.EventHub()
        try:
            await _start(source, lambda _: None)
            # 本轮循环归还控制权前，后台 publish 无法开始消费。
            for i in range(10):
                source.publish({"type": "task_deleted", "task_id": str(i)})
            await asyncio.wait_for(broker.resync_sent.wait(), timeout=2)
            assert [message["task_id"] for _, message in broker.sent] == ["6", "7", "8", "9", ""]
        finally:
            await source.stop_redis()

    asyncio.run(scenario())


def test_queue_signal_only_wakes_claim_waiters_and_covers_early_notification(monkeypatch):
    async def scenario():
        broker = _Broker()
        monkeypatch.setattr(events, "_open_redis", lambda url: _Client(broker))
        source, remote = events.EventHub(), events.EventHub()
        try:
            local_queue = await _start(source, lambda _: None)
            remote_queue = await _start(remote, lambda _: None)
            local_generation = source.queue_generation()
            remote_generation = remote.queue_generation()
            remote_waiter = asyncio.create_task(remote.wait_for_queue_change(remote_generation, 10))
            # 模拟 Worker 正在重查数据库时到达事件。等待必须立即返回并补查。
            await asyncio.to_thread(source.publish, {"type": "queue_changed"})
            await asyncio.wait_for(source.wait_for_queue_change(local_generation, 10), timeout=2)
            await asyncio.wait_for(remote_waiter, timeout=2)
            assert source.queue_generation() == local_generation + 1
            assert remote.queue_generation() == remote_generation + 1
            assert local_queue.empty()
            assert remote_queue.empty()
        finally:
            await source.stop_redis()
            await remote.stop_redis()

    asyncio.run(scenario())
