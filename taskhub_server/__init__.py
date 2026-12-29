# -*- coding: utf-8 -*-
"""本仓设备调度网关（FastAPI + MySQL 或 SQLite）。

- 设备调度：``/dispatch/*``（对齐 ``take_dispatch_task`` / ``python -m scheduler``）

管理前端走 ``/api/admin/*``；Worker 不要依赖管理 API。
"""

__version__ = "0.1.0"
