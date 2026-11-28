# -*- coding: utf-8 -*-
"""公共任务队列网关客户端（对照影刀 module3）。

- 正式用法：``TaskHubClient``
- 临时过渡：``yingdao_queue`` 中的中文过程式 API（``查看队列`` / ``取任务`` 等）
"""

from .client import TaskHubClient, TaskHubError, normalize_dispatch_envelope
from .yingdao_queue import (
    ack_task,
    get_client,
    list_queue,
    requeue_task,
    reset_default_client,
    set_task_status,
    take_task,
    重新入队,
    取任务,
    更新任务状态,
    查看队列,
    置任务状态,
)

__all__ = [
    "TaskHubClient",
    "TaskHubError",
    "normalize_dispatch_envelope",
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
