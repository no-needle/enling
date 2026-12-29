# -*- coding: utf-8 -*-
"""CDP 附着创建页：监听采签 + 页内 execute_js（对照 process69 / module4）。

策略
----
1. ``connect_over_cdp`` 附着真实 Chrome（须已登录抖店）
2. 打开 / 刷新 ``ffa/g/create``
3. ``NetworkListener`` 等待 URL 含 ``a_bogus=``（默认优先 ``check_version``）
4. 从 query 解析 ``msToken`` / ``a_bogus``
5. ``page.evaluate`` 作为 ``publish_product(..., execute_js=)``

不把抽取逻辑放进公共 ``browser.listen``（设计约定：业务包自解析）。
"""

from __future__ import annotations

# os：读 CDP / 创建页 URL。
import os

# time：导航后短等。
import time

# unquote：query 解码。
from urllib.parse import unquote

# typing：回调与摘要。
from typing import Any, Callable

from taskhub_browser import NetworkListener, parse_query

from ..client import DEFAULT_SESSION_PATH
from ..session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    write_session_payload,
)

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from taskhub_browser.rpa import rpa_action

DEFAULT_CREATE_URL = "https://fxg.jinritemai.com/ffa/g/create?"


class BrowserRiskError(Exception):
    """浏览器采签 / 现签失败。"""


def extract_risk_from_url(url: str) -> dict[str, str] | None:
    """从请求 URL 解析 msToken / a_bogus；缺 a_bogus 则返回 None。"""
    q = parse_query(url)
    ab = unquote(q.get("a_bogus") or "")
    if not ab:
        return None
    return {
        "msToken": unquote(q.get("msToken") or q.get("ms_token") or ""),
        "a_bogus": ab,
    }


class DoudianBrowserRiskSession:
    """持有创建页 page，提供采签与 execute_js。

    两种用法
    --------
    1. 上架主路径：``attach_page(page)`` —— 复用 ``DoudianPublishBrowser``
       已打开的日常 Chrome（不依赖 CDP 9222）
    2. 兼容：``connect()`` —— ``connect_over_cdp`` 附着已有调试浏览器
    """

    def __init__(
        self,
        *,
        cdp_url: str | None = None,
        create_url: str | None = None,
    ) -> None:
        self.cdp_url = (
            cdp_url or os.getenv("DOUDIAN_CHROME_CDP", "") or ""
        ).strip()
        self.create_url = (
            create_url
            or os.getenv("DOUDIAN_CREATE_URL", "")
            or DEFAULT_CREATE_URL
        ).strip()
        self._pw = None
        self._browser = None
        self._page = None
        self._listener: NetworkListener | None = None
        # owns_browser=False：page 来自 PublishBrowser，close 时不杀浏览器
        self._owns_browser = True

    @classmethod
    def from_page(
        cls,
        page: Any,
        *,
        create_url: str | None = None,
        browser: Any = None,
    ) -> "DoudianBrowserRiskSession":
        """附着已有 page（日常 Chrome 运行时），不新建 CDP 连接。"""
        obj = cls(cdp_url="attached://publish-browser", create_url=create_url)
        obj._page = page
        obj._browser = browser
        obj._owns_browser = False
        return obj

    @property
    def page(self) -> Any:
        if self._page is None:
            raise BrowserRiskError("尚未 connect()/attach")
        return self._page

    def connect(self, *, navigate: bool = True) -> None:
        """附着 CDP；可选导航到创建页。"""
        if self._page is not None and not self._owns_browser:
            # 已由 from_page 附着
            self._prepare_create_page(navigate=navigate)
            return

        if not self.cdp_url:
            raise BrowserRiskError(
                "未设置 CDP。请传 cdp_url 或环境变量 DOUDIAN_CHROME_CDP；"
                "上架推荐走 DoudianPublishBrowser（日常 Chrome）"
            )
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise BrowserRiskError(
                "缺少 playwright。请执行: pip install playwright"
            ) from exc

        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
        except Exception as exc:
            self.close()
            raise BrowserRiskError(f"无法连接 CDP {self.cdp_url!r}: {exc}") from exc

        contexts = list(self._browser.contexts)
        if not contexts:
            self.close()
            raise BrowserRiskError("CDP 浏览器无 context")
        pages = list(contexts[0].pages)
        self._page = pages[0] if pages else contexts[0].new_page()
        self._owns_browser = True
        self._prepare_create_page(navigate=navigate)

    def _prepare_create_page(self, *, navigate: bool = True) -> None:
        """导航到创建页并做验证码门闩；失败时仅在 owns_browser 时整体 close。"""
        if navigate and self.create_url:
            try:
                rpa_action(self.page.goto,
                    self.create_url,
                    wait_until="domcontentloaded",
                    timeout=60_000,
                )
            except Exception as exc:
                if self._owns_browser:
                    self.close()
                raise BrowserRiskError(f"打开创建页失败: {exc}") from exc
            time.sleep(1.5)

        self._listener = NetworkListener(self.page)
        # 创建页若弹出滑块/图形验证码：阻塞等人处理（不自动过码）
        try:
            from .human_gate import CaptchaDetected, CaptchaWaitTimeout, ensure_page_no_captcha

            ensure_page_no_captcha(self.page, stage="打开创建页")
        except (CaptchaWaitTimeout, CaptchaDetected) as exc:
            if self._owns_browser:
                self.close()
            raise BrowserRiskError(str(exc)) from exc

    def close(self) -> None:
        if self._listener is not None:
            try:
                self._listener.close()
            except Exception:  # noqa: BLE001
                pass
            self._listener = None
        if not self._owns_browser:
            # page 由 PublishBrowser 管理，这里只摘掉引用
            self._page = None
            self._browser = None
            return
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:  # noqa: BLE001
                pass
            self._browser = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:  # noqa: BLE001
                pass
            self._pw = None
        self._page = None

    def __enter__(self) -> "DoudianBrowserRiskSession":
        self.connect()
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def execute_js(self, script: str) -> Any:
        """MAIN world evaluate；供 browser_sign / publish_product。"""
        return self.page.evaluate(script)

    def sync_session_cookies(
        self, session_path: str | None = None
    ) -> dict[str, Any]:
        """把当前浏览器 Cookie 写入 ``.doudian_session.json``。"""
        if self._page is None:
            raise BrowserRiskError("尚未 connect()/attach")
        cookies: list[dict[str, Any]] = []
        # CDP Browser：有 contexts；persistent context：自身即 context，直接 cookies()
        if self._browser is not None and hasattr(self._browser, "contexts"):
            for ctx in self._browser.contexts:
                for c in ctx.cookies():
                    cookies.append(dict(c))
        elif self._browser is not None and hasattr(self._browser, "cookies"):
            for c in self._browser.cookies():
                cookies.append(dict(c))
        elif hasattr(self._page, "context"):
            for c in self._page.context.cookies():
                cookies.append(dict(c))
        else:
            raise BrowserRiskError("无法从 page 读取 Cookie")
        path = DEFAULT_SESSION_PATH if session_path is None else session_path
        try:
            payload = cookies_to_session_payload(cookies)
        except SessionImportError as exc:
            raise BrowserRiskError(str(exc)) from exc
        write_session_payload(payload, path)
        return payload

    def harvest_risk_params(
        self,
        *,
        url_contains: str = "check_version",
        reload: bool = True,
        timeout_s: float = 30,
    ) -> dict[str, str]:
        """刷新页面并等待带 a_bogus 的请求。

        对齐影刀：先监听 → reload → 从 URL 拆 msToken/a_bogus。
        使用 Playwright ``expect_request``：先挂等待再 reload，避免漏掉首包。
        """
        if self._page is None:
            raise BrowserRiskError("尚未 connect()")

        def _match_strict(req: Any) -> bool:
            url = str(getattr(req, "url", "") or "")
            if url_contains and url_contains not in url:
                return False
            return extract_risk_from_url(url) is not None

        def _match_any(req: Any) -> bool:
            url = str(getattr(req, "url", "") or "")
            return extract_risk_from_url(url) is not None

        timeout_ms = int(max(1.0, float(timeout_s)) * 1000)
        try:
            with self._page.expect_request(
                _match_strict, timeout=timeout_ms
            ) as info:
                if reload:
                    rpa_action(self._page.reload,
                        wait_until="domcontentloaded", timeout=60_000
                    )
                elif self.create_url:
                    rpa_action(self._page.goto,
                        self.create_url,
                        wait_until="domcontentloaded",
                        timeout=60_000,
                    )
            req = info.value
        except Exception:
            # 严格 pattern 失败则放宽为任意 a_bogus，再触发一次轻导航
            try:
                with self._page.expect_request(
                    _match_any, timeout=min(timeout_ms, 15000)
                ) as info2:
                    rpa_action(self._page.reload,
                        wait_until="domcontentloaded", timeout=60_000
                    )
                req = info2.value
            except Exception as exc:
                raise BrowserRiskError(
                    f"监听超时：未捕获含 a_bogus 的请求（pattern={url_contains!r}）"
                ) from exc

        got = extract_risk_from_url(str(req.url))
        if not got:
            raise BrowserRiskError(f"URL 无 a_bogus: {req.url!r}")

        try:
            from .human_gate import CaptchaDetected, CaptchaWaitTimeout, ensure_page_no_captcha

            ensure_page_no_captcha(self._page, stage="采签后")
        except (CaptchaWaitTimeout, CaptchaDetected) as exc:
            raise BrowserRiskError(str(exc)) from exc
        return got


def make_execute_js(session: DoudianBrowserRiskSession) -> Callable[[str], Any]:
    """包装成 publish_product 需要的 execute_js 回调。

    若页面现签报错文案像验证码：阻塞等人处理后再重试一次。
    """

    def _run(script: str) -> Any:
        from .human_gate import (
            CaptchaDetected,
            CaptchaWaitTimeout,
            ensure_page_no_captcha,
            maybe_wait_on_error_text,
        )

        try:
            ensure_page_no_captcha(session.page, stage="execute_js前")
        except (CaptchaWaitTimeout, CaptchaDetected):
            raise
        try:
            return session.execute_js(script)
        except Exception as exc:
            if maybe_wait_on_error_text(
                str(exc), page=session.page, stage="execute_js"
            ):
                ensure_page_no_captcha(session.page, stage="execute_js重试前")
                return session.execute_js(script)
            raise

    return _run
