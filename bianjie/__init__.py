"""边界BI API 客户端包。

包的公开入口只暴露最常用的两个符号：
- BianjieClient：登录 + 后续请求
- LoginError：业务登录失败异常

这样使用者可以写 `from bianjie import BianjieClient`，不必关心内部模块划分。

`__all__` 的作用：
    限制 `from bianjie import *` 时导出哪些名字，也是“公共 API 清单”的文档约定。
"""

from .client import LoginError, SessionExpiredError, BianjieClient
from .demand import DemandApiError
from .device_collect import ensure_device_id
from .device_store import resolve_device_id

__all__ = [
    "DemandApiError",
    "LoginError",
    "SessionExpiredError",
    "BianjieClient",
    "ensure_device_id",
    "resolve_device_id",
]
