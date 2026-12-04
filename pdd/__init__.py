# -*- coding: utf-8 -*-
"""拼多多商家后台（mms.pinduoduo.com）业务包：全闭环纯接口上架。

职责
----
- ``PddClient``：Cookie Session 读写 + 通用 API 调用（anti-content 注入点、节流）
- ``pdd.login``：登录（会话探针 + CDP 浏览器登录 + Cookie 落盘）
- ``pdd.galerie``：图片三段式直传
- ``pdd.publish``：``create_new`` → ``save`` → ``submit`` + 编排层 ``pipeline`` + 飞书适配
- ``pdd.goods``：上架后校验（商品页 + 素材状态）
- 错误分层：``SessionImportError`` / ``PddApiError`` / ``PddSessionExpiredError``

边界
----
不做「纯接口账密登录」的协议复现：登录走浏览器（账号密码 + 图形验证码识别 / 短信 /
人工），拿到 Cookie 后所有业务动作都是纯 HTTP——实测整条上架链路不需要
``anti-content``，也不需要浏览器。

典型用法::

    from pdd.login import ensure_login
    from pdd.publish.pipeline import PublishOptions, publish_from_task_params

    ensure_login()                                   # 有 Session 就复用
    report = publish_from_task_params(
        {"商品标题": "…", "主图": ["…"], "售价": 2990, "库存": 100},
        options=PublishOptions(do_submit=True),
    )

多账号（两个店铺同时跑）::

    from pdd import PddClient

    client = PddClient(account="哇爱-旗舰店")   # → pdd/.pdd_sessions/哇爱-旗舰店.json
    client.load_session()                       # 每次请求后 Cookie 变化会自动回写该文件

后续可加（见 ``pdd/docs/README.md`` 待办）
------------------------------------------
``pdd/goods/`` 商品列表/改价/上下架；类目属性模板接口；多 SKU 规格模板。
"""

from __future__ import annotations

from pathlib import Path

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
from .publish.pipeline import (
    PublishError,
    PublishOptions,
    dump_report,
    publish_from_task_params,
)
from .session.import_cookies import SessionImportError
from .session.store import AccountMeta, AccountStore
from .session.watcher import CookieWatcher, WatchTarget

PACKAGE_DIR = Path(__file__).resolve().parent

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
    "publish_from_task_params",
    "PublishOptions",
    "PublishError",
    "dump_report",
    # 上架后校验
    "verify_published",
    "fetch_goods_page",
    "GoodsVerifyResult",
    "GoodsPageState",
]
