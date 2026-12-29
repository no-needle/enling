# -*- coding: utf-8 -*-
"""天猫 / 千牛商家后台（Cookie Session；一期仅探活）。

对齐本仓 ``doudian``：

- 影刀 / 浏览器：Cookie 导入
- 本包：Session 落盘 + whoami / 发布页探活
- **不**实现开放平台 appkey，**不**在一期做上架提交
"""

from .client import (
    DEFAULT_API_BASE,
    DEFAULT_DOMAIN,
    DEFAULT_SESSION_PATH,
    TOKEN_COOKIE_NAME,
    SessionExpiredError,
    TmallClient,
)
from .session.import_cookies import SessionImportError, import_cookie_header, import_cookies_any

__all__ = [
    "DEFAULT_API_BASE",
    "DEFAULT_DOMAIN",
    "DEFAULT_SESSION_PATH",
    "TOKEN_COOKIE_NAME",
    "SessionExpiredError",
    "SessionImportError",
    "TmallClient",
    "import_cookie_header",
    "import_cookies_any",
]
