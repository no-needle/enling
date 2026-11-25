# -*- coding: utf-8 -*-
"""影刀 module3 队列 API 的临时过渡封装。

背景
----
影刀 ``module3.py`` 用过程式中文函数操作任务网关
（``查看队列`` / ``取任务`` / ``更新任务状态`` / …）。
本模块把同一套调用迁到 ``common.taskhub``，方便业务先从影刀搬过来；
**正式编排请优先用** ``TaskHubClient``（类接口，便于注入/单测）。

配置（仓库根 ``.env``，禁止把口令写进代码）
------------------------------------------
- ``TASKHUB_BASE_URL``：只填域名/端口，例如 ``https://hub.waai.space``
- ``TASKHUB_TOKEN`` 或兼容 ``GATEWAY_TOKEN``：网关口令

知识点
------
- 鉴权头 ``X-Auth-Token``；长轮询取任务时客户端 timeout > 服务端 wait
- HTTP 204 / 空体 → 队列空，返回 ``None``
"""

from __future__ import annotations

# typing：任务 dict。
from typing import Any

from .client import TaskHubClient, TaskHubError

# 模块级默认客户端：懒创建，读环境变量。临时过渡用；正式代码请自行构造 Client。
_client: TaskHubClient | None = None


def reset_default_client() -> None:
    """清掉缓存客户端（单测改环境变量后调用）。"""
    global _client
    _client = None


def get_client(
    *,
    base_url: str | None = None,
    token: str | None = None,
) -> TaskHubClient:
    """取默认客户端；传入 base_url/token 则强制新建（不写回缓存）。"""
    global _client
    if base_url is not None or token is not None:
        return TaskHubClient(base_url=base_url, token=token)
    if _client is None:
        _client = TaskHubClient()
    return _client


def 查看队列(
    channel: str,
    shop: str,
    状态: str | None = None,
    limit: int = 200,
    *,
    client: TaskHubClient | None = None,
) -> list[dict[str, Any]]:
    """只读查看队列；不会取走任务。对照影刀 ``查看队列``。"""
    hub = client or get_client()
    return hub.list_statuses(channel, shop, status=状态, limit=limit)


def 取任务(
    channel: str,
    shop: str,
    consumer: str,
    wait_seconds: float = 20,
    *,
    client: TaskHubClient | None = None,
) -> dict[str, Any] | None:
    """取一条任务；空队列返回 None。对照影刀 ``取任务``。"""
    hub = client or get_client()
    return hub.take_task(
        channel, shop, consumer, wait_seconds=wait_seconds
    )


def 更新任务状态(
    task: dict[str, Any] | str,
    成功: bool = True,
    备注: str = "",
    *,
    client: TaskHubClient | None = None,
) -> dict[str, Any] | None:
    """确认完成或异常。对照影刀 ``更新任务状态``。"""
    hub = client or get_client()
    return hub.ack_task(task, ok=bool(成功), error=备注 or "")


def 置任务状态(
    channel: str,
    shop: str,
    link_no: str,
    状态: str,
    备注: str = "",
    *,
    client: TaskHubClient | None = None,
) -> dict[str, Any] | None:
    """按渠道+店铺+链接编号直接置状态。对照影刀 ``置任务状态``。"""
    hub = client or get_client()
    return hub.set_status(channel, shop, link_no, 状态, note=备注)


def 重新入队(
    channel: str,
    shop: str,
    link_no: str,
    *,
    client: TaskHubClient | None = None,
) -> dict[str, Any] | None:
    """救援：执行中任务重新入队。对照影刀 ``重新入队``。"""
    hub = client or get_client()
    return hub.requeue(channel, shop, link_no)


# 英文别名（同一套临时过渡 API，给不想写中文标识符的调用方）
list_queue = 查看队列
take_task = 取任务
ack_task = 更新任务状态
set_task_status = 置任务状态
requeue_task = 重新入队

__all__ = [
    "TaskHubError",
    "ack_task",
    "get_client",
    "list_queue",
    "requeue_task",
    "reset_default_client",
    "set_task_status",
    "take_task",
    "重新入队",
    "取任务",
    "更新任务状态",
    "查看队列",
    "置任务状态",
]
