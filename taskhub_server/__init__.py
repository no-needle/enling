# -*- coding: utf-8 -*-
"""本仓双队列调度网关（FastAPI + SQLite）。

两套队列
--------
- 商品队列：``/tasks/*``（兼容现有 ``TaskHubClient.take_task``）
- 设备调度：``/dispatch/*``（对齐 ``take_dispatch_task`` / ``python -m scheduler``）

管理前端走 ``/api/admin/*``；Worker 不要依赖管理 API。
"""

__version__ = "0.1.0"
