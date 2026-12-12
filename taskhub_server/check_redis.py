"""从 Server 容器验证实际 Redis 连接和订阅权限。

使用与调度服务相同的 redis-py 客户端。只检查 PING 与配置频道的订阅回执，
不会向生产通知频道发布消息，也不会读写旧渠道队列里的键。
"""

from __future__ import annotations

# asyncio：为网络检查设置整体超时，并在退出前关闭异步客户端。
import asyncio

# sys：向标准错误输出不含连接地址的故障信息。
import sys

from .app.db import server_config
from .app.events import _open_redis, redis_settings


async def _check(url: str, channel: str) -> None:
    client = _open_redis(url)
    try:
        if not await client.ping():
            raise RuntimeError("Redis 未返回 PONG")
        async with client.pubsub() as subscriber:
            await subscriber.subscribe(channel)
            reply = await subscriber.get_message(timeout=3)
            # Redis 的 SUBSCRIBE 回执表示服务器接受了该账号订阅指定频道的请求。
            if not reply or reply["type"] != "subscribe" or reply["channel"] not in (channel, channel.encode()):
                raise TimeoutError("未收到 Redis 订阅回执")
            await subscriber.unsubscribe(channel)
    finally:
        await client.aclose()


def main() -> int:
    url, channel = redis_settings(server_config())
    if not url:
        print("未配置 Redis 连接地址", file=sys.stderr)
        return 2
    try:
        asyncio.run(asyncio.wait_for(_check(url, channel), timeout=8))
    except Exception as exc:
        # Redis 驱动异常可能包含连接细节。仅输出异常名称，便于区分认证和网络故障。
        print(f"Redis 连接或订阅检查失败（{type(exc).__name__}）", file=sys.stderr)
        return 1
    print("Redis 认证连接与订阅检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
