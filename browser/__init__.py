"""浏览器公共能力（多项目可复用）。

本期：Cookie / CDP → 通用 session。后续可扩展其它浏览器相关方法。
"""

from .cdp import (
    default_chrome_user_data_dir,
    fetch_cookies_via_cdp,
    format_cdp_setup_help,
)
from .cookies import BrowserSessionError, filter_cookies_by_domain, parse_cookie_header
from .session import (
    build_session_payload,
    import_from_cdp,
    import_from_cookie_header,
    load_session,
    write_session,
)

__all__ = [
    "BrowserSessionError",
    "build_session_payload",
    "default_chrome_user_data_dir",
    "fetch_cookies_via_cdp",
    "filter_cookies_by_domain",
    "format_cdp_setup_help",
    "import_from_cdp",
    "import_from_cookie_header",
    "load_session",
    "parse_cookie_header",
    "write_session",
]
