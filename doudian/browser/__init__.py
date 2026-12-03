# -*- coding: utf-8 -*-
"""抖店包内公共：真实浏览器登录 / 切店 / Session 同步。

推荐业务入口（不要只在 publish 里复制）
------------------------------------
- ``ensure_login``：打开入口后两条分支——未登录走短信；已进主页则按任务 ``shop`` 切店
- ``switch_shop``：已登录主页按任务 ``shop`` 顶栏切店
- ``on_merchant_homepage``：关键元素等判定是否已在账号主页
- ``DoudianPublishBrowser``：日常 Chrome 登录态拷贝到 ``.chrome_automation_profile``

上架专用采签、页内现签在 ``doudian.publish.risk`` / ``sign``。
"""

from .auth import (
    BrowserLoginError,
    ensure_login,
    logout,
    on_merchant_homepage,
    resolve_shop_name,
    switch_shop,
)
from .login import (
    ensure_browser_login,
    keepalive_browser_session,
    prepare_publish_browser,
    sync_session_from_cdp_once,
)
from .runtime import DoudianPublishBrowser
from .shop_switch import (
    ensure_target_shop,
    select_account_shop,
    shop_name_matches,
)

__all__ = [
    "BrowserLoginError",
    "DoudianPublishBrowser",
    "ensure_login",
    "logout",
    "switch_shop",
    "on_merchant_homepage",
    "ensure_target_shop",
    "select_account_shop",
    "resolve_shop_name",
    "shop_name_matches",
    "ensure_browser_login",
    "prepare_publish_browser",
    "keepalive_browser_session",
    "sync_session_from_cdp_once",
]
