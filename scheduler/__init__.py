# -*- coding: utf-8 -*-
"""设备级任务调度常驻进程。

职责
----
按本机 ``DEVICE_ID`` 从恩零调度队列取消息（``job`` + ``payload``），
交给 ``taskhub_sdk.registry.run_job`` 执行，再 ack。

用法::

    # 根 .env：TASKHUB_* + DEVICE_ID=waai004
    python -m scheduler
"""

from .worker import run_worker

__all__ = ["run_worker"]
