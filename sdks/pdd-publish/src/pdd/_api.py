"""拼多多平台客户端。商品上架编排和队列入口由应用提供。"""

from __future__ import annotations

from taskhub_core.envload import platform_state_dir  # 保留原设备上的业务目录。

from .client import (
    DEFAULT_API_BASE,
    DEFAULT_DOMAIN,
    DEFAULT_SESSION_PATH,
    PddApiError,
    PddClient,
    PddSessionExpiredError,
)
from .anti_content import AntiContent, AntiContentMissing, parse_devtools
from .galerie import DEFAULT_BUCKET_TAG, GalerieError, PddGalerie
from .goods import GoodsPageState, GoodsVerifyResult, fetch_goods_page, verify_published
from .login import PddLoginError, browser_login, ensure_login, probe_session
from .material import GoodsMaterial, MaterialError, get_goods_material
from .errors import PublishError
from .session.import_cookies import SessionImportError
from .session.store import AccountMeta, AccountStore
from .session.watcher import CookieWatcher, WatchTarget

PACKAGE_DIR = platform_state_dir("pdd")

__all__ = [
    "PACKAGE_DIR",
    "DEFAULT_SESSION_PATH",
    "DEFAULT_DOMAIN",
    "DEFAULT_API_BASE",
    "PddClient",
    "PddApiError",
    "PddSessionExpiredError",
    "SessionImportError",
    # 多账号 Session
    "AccountStore",
    "AccountMeta",
    "CookieWatcher",
    "WatchTarget",
    # 反爬凭证
    "AntiContent",
    "AntiContentMissing",
    "parse_devtools",
    # 登录
    "PddLoginError",
    "ensure_login",
    "browser_login",
    "probe_session",
    # 图片上传
    "PddGalerie",
    "GalerieError",
    "DEFAULT_BUCKET_TAG",
    # 商品素材信息
    "get_goods_material",
    "GoodsMaterial",
    "MaterialError",
    # 上架编排
    "PublishError",
    # 上架后校验
    "verify_published",
    "fetch_goods_page",
    "GoodsVerifyResult",
    "GoodsPageState",
]
