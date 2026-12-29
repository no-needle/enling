"""浏览器公共能力（多项目可复用）。

本期：Cookie / CDP → 通用 session；Playwright 页面网络监听；必要时拉起调试 Chrome。
"""

from .cdp import (
    default_chrome_user_data_dir,
    fetch_cookies_via_cdp,
    format_cdp_setup_help,
)
from .cookies import BrowserSessionError, filter_cookies_by_domain, parse_cookie_header
from .launch import (
    ChromeLaunchError,
    chrome_profile_locked,
    ensure_automation_chrome_cdp,
    ensure_chrome_cdp,
    find_chrome_executable,
    isolated_debug_user_data_dir,
    launch_chrome_with_cdp,
    parse_cdp_port,
    probe_cdp,
    resolve_user_data_dir,
)
from .profile_sync import (
    DEFAULT_AUTOMATION_PROFILE_DIRNAME,
    ProfileSyncError,
    automation_user_data_dir,
    sync_daily_default_profile,
)
from .listen import (
    BrowserListenError,
    BrowserListenTimeout,
    CapturedRequest,
    CapturedResponse,
    NetworkListener,
    parse_query,
)
from .session import (
    build_session_payload,
    import_from_cdp,
    import_from_cookie_header,
    load_session,
    write_session,
)

__all__ = [
    "BrowserListenError",
    "BrowserListenTimeout",
    "BrowserSessionError",
    "CapturedRequest",
    "CapturedResponse",
    "ChromeLaunchError",
    "DEFAULT_AUTOMATION_PROFILE_DIRNAME",
    "NetworkListener",
    "ProfileSyncError",
    "automation_user_data_dir",
    "build_session_payload",
    "chrome_profile_locked",
    "default_chrome_user_data_dir",
    "ensure_automation_chrome_cdp",
    "ensure_chrome_cdp",
    "fetch_cookies_via_cdp",
    "filter_cookies_by_domain",
    "find_chrome_executable",
    "format_cdp_setup_help",
    "import_from_cdp",
    "import_from_cookie_header",
    "isolated_debug_user_data_dir",
    "launch_chrome_with_cdp",
    "load_session",
    "parse_cdp_port",
    "parse_cookie_header",
    "parse_query",
    "probe_cdp",
    "resolve_user_data_dir",
    "sync_daily_default_profile",
    "write_session",
]
