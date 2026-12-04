# -*- coding: utf-8 -*-
"""Session / Cookie 管理。

对外暴露三类能力：

1. ``import_cookies``：单账号 Cookie 头 / CDP → Session 文件（老用法，仍兼容）；
2. ``store``：**多账号仓库**（``AccountStore``）——按别名隔离，原子写 + 跨进程锁；
3. ``watcher``：Cookie 守护（``CookieWatcher``）——定时把浏览器 Cookie 同步回文件。

多账号是现在的主路径：业务代码只需要 ``PddClient(account="哇爱-旗舰店")``。
"""

from .import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    filter_pdd_cookies,
    format_cdp_setup_help,
    import_browser_session,
    import_cookie_header,
    parse_cookie_header,
    write_session_payload,
)
from .store import (
    DEFAULT_SESSION_DIR,
    STATUS_ACTIVE,
    STATUS_EXPIRED,
    STATUS_UNKNOWN,
    AccountMeta,
    AccountStore,
    cookie_fingerprint,
    mask_token,
    merge_cookies,
    normalize_alias,
    resolve_store_dir,
)
from .watcher import CookieWatcher, WatchTarget, parse_watch_targets

__all__ = [
    # 单账号导入（兼容）
    "SessionImportError",
    "cookies_to_session_payload",
    "filter_pdd_cookies",
    "format_cdp_setup_help",
    "import_browser_session",
    "import_cookie_header",
    "parse_cookie_header",
    "write_session_payload",
    # 多账号仓库
    "DEFAULT_SESSION_DIR",
    "STATUS_ACTIVE",
    "STATUS_EXPIRED",
    "STATUS_UNKNOWN",
    "AccountMeta",
    "AccountStore",
    "cookie_fingerprint",
    "mask_token",
    "merge_cookies",
    "normalize_alias",
    "resolve_store_dir",
    # Cookie 守护
    "CookieWatcher",
    "WatchTarget",
    "parse_watch_targets",
]
