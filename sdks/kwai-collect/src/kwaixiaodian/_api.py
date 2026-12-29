"""快手小店生意通（syt.kwaixiaodian.com）业务包。

本期：Cookie Session 落盘/加载 + 协作视频 ``photo/list``（不做账密登录）。
公开入口：
- KwaixiaodianClient：load/save/clear session + photo_list
- SessionImportError / PhotoListError
"""

from __future__ import annotations

from taskhub_core.envload import platform_state_dir  # 保留原设备上的业务目录。

from .client import (
    DEFAULT_API_BASE,
    DEFAULT_DOMAIN,
    DEFAULT_SESSION_PATH,
    KwaixiaodianClient,
    PhotoListError,
    SessionExpiredError,
    default_seven_day_window,
    value_field,
)
from .session.import_cookies import SessionImportError

PACKAGE_DIR = platform_state_dir("kwaixiaodian")

__all__ = [
    "PACKAGE_DIR",
    "DEFAULT_SESSION_PATH",
    "DEFAULT_DOMAIN",
    "DEFAULT_API_BASE",
    "KwaixiaodianClient",
    "PhotoListError",
    "SessionExpiredError",
    "SessionImportError",
    "value_field",
    "default_seven_day_window",
]
