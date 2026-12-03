"""抖店（fxg.jinritemai.com）业务包。

分工
----
- 包内公共：``client`` / ``session`` / ``browser.auth``（登录 + 主页切店）
- 上架域：``publish``（流水线、采签现签、飞书商品/规格/素材）
- 说明见 ``docs/``

浏览器登录 / 切店请优先用::

    from doudian import ensure_login, switch_shop, DoudianPublishBrowser
"""

from .browser.auth import ensure_login, logout, on_merchant_homepage, switch_shop
from .browser.login import (
    BrowserLoginError,
    ensure_browser_login,
    keepalive_browser_session,
    prepare_publish_browser,
    sync_session_from_cdp_once,
)
from .browser.runtime import DoudianPublishBrowser
from .browser.shop_switch import (
    ensure_target_shop,
    resolve_shop_name,
    shop_name_matches,
)
from .client import DoudianClient, SessionExpiredError, make_request_lid
from .publish.auto import AutoPublishError, publish_one_record, run_auto_publish_loop
from .publish.category import (
    list_category_children,
    resolve_category_by_names,
    search_category,
)
from .publish.pipeline import build_product_link, publish_product
from .publish.product import (
    ProductApiError,
    ProductPublisher,
    build_description_html,
    build_goods_category_value,
    build_pic_value,
    build_publish_model,
    build_sku_detail,
    build_spec_detail,
    extract_schema_context,
    fen_to_yuan,
    goods_category_from_resolve,
    list_category_property_defs,
    make_publish_id,
    schema_default_values,
    wrap_schema_field,
    wrap_schema_model,
    yuan_to_fen,
)
from .publish.risk import BrowserRiskError, DoudianBrowserRiskSession, extract_risk_from_url
from .publish.sign import (
    add_with_schema_via_browser,
    get_schema_via_browser,
    signed_json_post,
)
from .session.import_cookies import SessionImportError, import_cookies_any

__all__ = [
    "DoudianClient",
    "SessionExpiredError",
    "SessionImportError",
    "BrowserLoginError",
    "BrowserRiskError",
    "AutoPublishError",
    "DoudianBrowserRiskSession",
    "ProductApiError",
    "ProductPublisher",
    "publish_product",
    "publish_one_record",
    "run_auto_publish_loop",
    "build_product_link",
    "import_cookies_any",
    "ensure_browser_login",
    "prepare_publish_browser",
    "DoudianPublishBrowser",
    "ensure_login",
    "logout",
    "switch_shop",
    "on_merchant_homepage",
    "ensure_target_shop",
    "resolve_shop_name",
    "shop_name_matches",
    "keepalive_browser_session",
    "sync_session_from_cdp_once",
    "extract_risk_from_url",
    "get_schema_via_browser",
    "add_with_schema_via_browser",
    "signed_json_post",
    "make_publish_id",
    "make_request_lid",
    "list_category_children",
    "resolve_category_by_names",
    "search_category",
    "build_goods_category_value",
    "build_sku_detail",
    "build_spec_detail",
    "build_pic_value",
    "build_publish_model",
    "build_description_html",
    "wrap_schema_field",
    "wrap_schema_model",
    "extract_schema_context",
    "list_category_property_defs",
    "schema_default_values",
    "goods_category_from_resolve",
    "yuan_to_fen",
    "fen_to_yuan",
]
