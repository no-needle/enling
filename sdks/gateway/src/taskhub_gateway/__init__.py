"""设备调度网关接口。业务应用只消费调度任务。"""
# -*- coding: utf-8 -*-
from .client import TaskHubClient, TaskHubError, normalize_dispatch_envelope

__all__ = ["TaskHubClient", "TaskHubError", "normalize_dispatch_envelope"]
