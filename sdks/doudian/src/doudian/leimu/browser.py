"""复用抖店自动化 Chrome、登录态和发布页现签来拉取 getSchema。

为什么需要浏览器：
``getSchema`` 的 ``a_bogus`` 绑定当次请求，现有抖店业务已确认在发布页由页面
SDK 同步 XHR 现签最贴近前端。这里不重写签名算法，也不复制登录流程，只把现有
``DoudianPublishBrowser``、``ensure_login``、``DoudianBrowserRiskSession`` 和
``get_schema_via_browser`` 串起来供本工具批量调用。

标准库与第三方用途：
- ``os``：读取环境变量里的店铺、会话路径和登录配置；
- ``pathlib``：拼默认会话文件路径。
"""

from __future__ import annotations

# os：读取 DOUDIAN_PUBLISH_SHOP / DOUDIAN_SESSION_FILE 等既有配置。
import os

# Path：会话文件路径统一处理。
from pathlib import Path

# typing：标注外部注入的返回值和上下文参数类型。
from typing import Any

from doudian.browser.auth import ensure_login
from doudian.browser.runtime import DoudianPublishBrowser
from doudian.client import DEFAULT_SESSION_PATH, DoudianClient
from doudian.publish.product import ProductPublisher
from doudian.publish.risk import DoudianBrowserRiskSession, make_execute_js
from doudian.publish.sign import get_schema_via_browser


def default_session_path() -> Path:
    """按环境变量选择现有抖店 Cookie 文件，默认仍使用抖店包内会话。"""
    explicit = (os.getenv("DOUDIAN_SESSION_FILE") or "").strip()
    return Path(explicit) if explicit else DEFAULT_SESSION_PATH


class SchemaBrowser:
    """一次登录、单个页面、多个类目连续读取属性定义的上下文管理器。

    用法::

        with SchemaBrowser(session_path=path) as env:
            env.client  # 与浏览器同步的 DoudianClient，可用于类目解析
            body = env.fetch_schema(leaf_id, title="属性模板采集", pic_urls=[])
    """

    def __init__(
        self,
        *,
        session_path: str | Path | None = None,
        shop: str | None = None,
        title: str = "属性模板采集",
        poll_interval_ms: int = 300,
    ) -> None:
        self.session_path = Path(session_path) if session_path else default_session_path()
        self.shop = (shop if shop is not None else os.getenv("DOUDIAN_PUBLISH_SHOP") or "").strip() or None
        self.title = title
        self.poll_interval_ms = poll_interval_ms
        self.browser: DoudianPublishBrowser | None = None
        self.risk: DoudianBrowserRiskSession | None = None
        self.client: DoudianClient | None = None
        self.publisher: ProductPublisher | None = None
        self._execute_js = None

    def __enter__(self) -> "SchemaBrowser":
        self.browser = DoudianPublishBrowser()
        self.browser.open()
        # 复用现有两分支登录：自动匹配当前浏览器登录态，必要时按仓库配置走选店/接码。
        ensure_login(
            self.browser,
            shop=self.shop,
            session_path=self.session_path,
            switch_after=bool(self.shop),
        )
        risk = DoudianBrowserRiskSession.from_page(
            self.browser.page,
            browser=self.browser.context,
        )
        risk.connect(navigate=True)
        self.risk = risk
        # 页面导航后再同步一次完整 Cookie，供直连类目接口复用同一店铺身份。
        risk.sync_session_cookies(self.session_path)
        client = DoudianClient()
        client.load_session(self.session_path)
        self.client = client
        self.publisher = ProductPublisher(client)
        self._execute_js = make_execute_js(risk)
        return self

    def fetch_schema(
        self,
        category_leaf_id: Any,
        *,
        title: str | None = None,
        pic_urls: list[str] | None = None,
    ) -> dict[str, Any]:
        """使用当前发布页签名调用 getSchema；每次调用只读，不提交商品。"""
        if self.publisher is None or self._execute_js is None:
            raise RuntimeError("SchemaBrowser 尚未进入上下文，请使用 with SchemaBrowser(...) as env")
        # 发布上下文 ID 由现有 ProductPublisher 生成，内部依赖当前店铺 Cookie。
        self.publisher.ensure_publish_id()
        return get_schema_via_browser(
            self.publisher,
            self._execute_js,
            category_leaf_id=category_leaf_id,
            title=self.title if title is None else title,
            pic_urls=pic_urls or [],
            category_appeal=False,
        )

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        # risk.close() 只解绑当前页面，不关闭统一 Chrome；最终 browser.close() 也走现有释放约定。
        if self.risk is not None:
            try:
                self.risk.close()
            except Exception:
                pass
        if self.browser is not None:
            try:
                self.browser.close()
            except Exception:
                pass
