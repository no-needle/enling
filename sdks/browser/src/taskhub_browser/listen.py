# -*- coding: utf-8 -*-
"""Playwright 页面网络请求/响应监听（业务无关公共能力）。

职责
----
主路径：``NetworkListener.connect_cdp`` 附着**已有用户数据**的真实 Chrome
（带登录态/历史的调试端口），在目标 tab 上监听 request/response。
提供过滤回调与 ``wait_for_*``（内部用 ``page.wait_for_event``，可在同步
Playwright 线程上正确泵 CDP 事件）。

不解析任何业务签名字段；调用方自行读 url/headers。

知识点
------
- 同步 Playwright 靠同一线程调度器读 CDP；``threading.Event.wait`` 会堵死泵事件，
  故 ``wait_for_*`` 必须走 ``page.wait_for_event``，不能自己堵线程。
- 新版 Chrome 对**默认**用户目录常忽略 ``--remote-debugging-port``；要附着
  「有历史」的配置，须用**非默认** ``--user-data-dir`` 启动并开调试端口
  （说明见 ``browser.cdp.format_cdp_setup_help``）。

标准库 / 第三方
--------------
- dataclasses：不可变快照
- logging：回调异常隔离时记日志，避免一条坏回调打断同事件其它订阅
- re / uuid / urllib.parse：过滤、订阅 id、query
- typing：Page 用 Any，避免未装 playwright 时无法 import 本模块
"""

from __future__ import annotations

# dataclasses：frozen 快照，回调里拿到的字段不受后续 Playwright 对象变化影响。
from dataclasses import dataclass

# logging：订阅回调抛错时记录，继续分发给其它 listener。
import logging

# re：url_regex；注册时编译，非法模式立刻 BrowserListenError。
import re

# uuid：每条 on_request/on_response 订阅生成唯一 id，供 off() 注销。
import uuid

# typing：Page 用 Any；回调与谓词类型标注。
from typing import Any, Callable

# urllib.parse：urlparse 取 query；parse_qs 拆 key=value。
from urllib.parse import parse_qs, urlparse

from .cdp import format_cdp_setup_help

_LOG = logging.getLogger(__name__)


class BrowserListenError(Exception):
    """浏览器网络监听失败（连接、选页、未 start 等）。"""


class BrowserListenTimeout(BrowserListenError):
    """wait_for_request / wait_for_response 超时。"""


def parse_query(url: str) -> dict[str, str]:
    """解析 URL query；重复 key 取最后一个。与业务无关。"""
    raw = parse_qs(urlparse(url).query, keep_blank_values=True)
    return {k: (v[-1] if v else "") for k, v in raw.items()}


@dataclass(frozen=True)
class CapturedRequest:
    """Playwright Request 的不可变快照，供过滤回调与 wait_for_* 共用。"""

    url: str
    method: str
    headers: dict[str, str]
    post_data: str | None
    resource_type: str
    frame_url: str | None


@dataclass(frozen=True)
class CapturedResponse:
    """Playwright Response 快照；内嵌 CapturedRequest 便于读关联请求。"""

    url: str
    status: int
    headers: dict[str, str]
    request: CapturedRequest


def select_page(browser: Any, *, url_contains: str | None = None) -> Any:
    """从 Playwright CDP 已连接浏览器中选 page；无 url_contains 时取首 context 首 tab。"""
    contexts = list(getattr(browser, "contexts", []) or [])
    if not contexts:
        raise BrowserListenError("CDP 浏览器没有可用 context，请先打开网页。")
    if url_contains:
        for ctx in contexts:
            for page in list(ctx.pages):
                if url_contains in (page.url or ""):
                    return page
        raise BrowserListenError(
            f"未找到 url 含 {url_contains!r} 的 page；请先打开目标站点。"
        )
    pages = list(contexts[0].pages)
    if not pages:
        raise BrowserListenError("当前 context 没有 page；请先打开网页。")
    return pages[0]


def _compile_url_regex(url_regex: str | None) -> re.Pattern[str] | None:
    """编译 url_regex；非法模式在注册/等待入口就失败，避免事件循环里爆 re.error。"""
    if url_regex is None:
        return None
    try:
        return re.compile(url_regex)
    except re.error as exc:
        raise BrowserListenError(f"非法 url_regex: {url_regex!r}") from exc


def _match_url(
    url: str,
    *,
    url_contains: str | None,
    url_re: re.Pattern[str] | None,
) -> bool:
    """URL 过滤器：contains 与已编译 regex 均指定时需同时满足。"""
    if url_contains is not None and url_contains not in url:
        return False
    if url_re is not None and url_re.search(url) is None:
        return False
    return True


def _capture_request(req: Any) -> CapturedRequest:
    """从 Playwright Request（或单测 FakeRequest）抽取字段，缺省用空串/None。"""
    frame = getattr(req, "frame", None)
    frame_url = getattr(frame, "url", None) if frame is not None else None
    headers = dict(getattr(req, "headers", {}) or {})
    return CapturedRequest(
        url=str(req.url),
        method=str(getattr(req, "method", "") or ""),
        headers=headers,
        post_data=getattr(req, "post_data", None),
        resource_type=str(getattr(req, "resource_type", "") or ""),
        frame_url=frame_url,
    )


def _capture_response(resp: Any) -> CapturedResponse:
    """从 Response 对象构建快照；request 子树同样走 _capture_request。"""
    req = _capture_request(resp.request)
    headers = dict(getattr(resp, "headers", {}) or {})
    return CapturedResponse(
        url=str(resp.url),
        status=int(resp.status),
        headers=headers,
        request=req,
    )


def _is_timeout_exc(exc: BaseException) -> bool:
    """识别 Playwright TimeoutError 及名称含 Timeout 的异常（含假 Page）。"""
    name = type(exc).__name__
    if "Timeout" in name:
        return True
    return "timeout" in str(exc).lower()


class NetworkListener:
    """在 Playwright Page 上注册 request/response 监听，并按 URL/谓词分发回调。

    推荐：``connect_cdp`` 附着真实 Chrome（保留该 user-data-dir 下的登录/历史），
    再用 ``wait_for_*`` / ``on_*`` 听网络。
    """

    def __init__(self, page: Any) -> None:
        if page is None:
            raise BrowserListenError("page 不能为空")
        self._page = page
        self._started = False
        self._owns_connection = False
        self._pw = None
        self._browser = None
        self._req_hook = None
        self._resp_hook = None
        # id -> (kind, callback, filters)：filters 含 url_contains / url_regex / url_re / predicate
        self._subs: dict[str, tuple[str, Callable, dict[str, Any]]] = {}

    @classmethod
    def connect_cdp(
        cls, cdp_url: str, *, url_contains: str | None = None
    ) -> NetworkListener:
        """附着已运行的 Chrome（``connect_over_cdp``），选 page；未 start。

        用途是连**真实、带用户数据**的浏览器，而不是 ``launch`` 一个空白 Chromium。
        调试端口须对该 user-data-dir 生效（通常需非默认 ``--user-data-dir``）。
        """
        url = (cdp_url or "").strip()
        if not url:
            raise BrowserListenError(
                "未设置 CDP 地址（如 http://127.0.0.1:9222）。\n"
                + format_cdp_setup_help()
            )
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise BrowserListenError(
                "缺少 playwright。请执行: pip install playwright"
            ) from exc
        pw = sync_playwright().start()
        try:
            browser = pw.chromium.connect_over_cdp(url)
        except Exception as exc:
            pw.stop()
            raise BrowserListenError(
                f"无法连接 CDP {url!r}。\n{format_cdp_setup_help()}\n原始错误: {exc}"
            ) from exc
        try:
            page = select_page(browser, url_contains=url_contains)
        except BrowserListenError:
            try:
                browser.close()
            finally:
                pw.stop()
            raise
        lis = cls(page)
        lis._owns_connection = True
        lis._pw = pw
        lis._browser = browser
        return lis

    def close(self) -> None:
        """停止监听并释放本对象占用的 Playwright 资源。

        若由 ``connect_cdp`` 创建（``_owns_connection``）：
        调用 Playwright ``browser.close()`` 仅**断开 CDP 附着**，与 ``browser/cdp.py`` 一致，
        **不会结束用户已启动的 Chrome 进程**；随后 ``pw.stop()`` 停止 Playwright 驱动。
        直接 ``NetworkListener(page)`` 构造的实例不持有连接，``close()`` 只做 ``stop()``。
        """
        self.stop()
        if self._owns_connection:
            try:
                if self._browser is not None:
                    # connect_over_cdp：close() 只断开附着，不杀用户 Chrome 进程
                    self._browser.close()
            finally:
                if self._pw is not None:
                    self._pw.stop()
            self._browser = None
            self._pw = None
            self._owns_connection = False

    def start(self) -> None:
        """向 page 注册底层钩子；重复调用幂等。"""
        if self._started:
            return
        self._req_hook = self._on_pw_request
        self._resp_hook = self._on_pw_response
        self._page.on("request", self._req_hook)
        self._page.on("response", self._resp_hook)
        self._started = True

    def stop(self) -> None:
        """从 page 摘下钩子；remove_listener 失败时吞掉异常以免脏状态卡死。"""
        if not self._started:
            return
        try:
            self._page.remove_listener("request", self._req_hook)
            self._page.remove_listener("response", self._resp_hook)
        except Exception:
            pass
        self._req_hook = None
        self._resp_hook = None
        self._started = False

    def on_request(
        self,
        callback: Callable[[CapturedRequest], Any],
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedRequest], bool] | None = None,
    ) -> str:
        """注册 request 回调；返回 listener_id，供 ``off`` 卸载。"""
        return self._add_sub(
            "request",
            callback,
            url_contains=url_contains,
            url_regex=url_regex,
            predicate=predicate,
        )

    def on_response(
        self,
        callback: Callable[[CapturedResponse], Any],
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedResponse], bool] | None = None,
    ) -> str:
        """注册 response 回调；返回 listener_id，供 ``off`` 卸载。"""
        return self._add_sub(
            "response",
            callback,
            url_contains=url_contains,
            url_regex=url_regex,
            predicate=predicate,
        )

    def off(self, listener_id: str) -> None:
        """按 ``on_request`` / ``on_response`` 返回的 id 移除订阅。"""
        self._subs.pop(listener_id, None)

    def wait_for_request(
        self,
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedRequest], bool] | None = None,
        timeout_s: float = 30.0,
    ) -> CapturedRequest:
        """阻塞等到首条匹配 request（``page.wait_for_event``，适合 CDP 真实 Chrome）。

        须先挂本调用，再在**同一 Playwright 线程**触发会产生流量的操作
        （``page.click`` / ``goto``），或让用户在已附着的真实 Chrome 里手动操作；
        挂载前已发出的请求不会被捕获。
        """
        return self._wait_for_event(
            "request",
            capture=_capture_request,
            url_contains=url_contains,
            url_regex=url_regex,
            predicate=predicate,
            timeout_s=timeout_s,
        )

    def wait_for_response(
        self,
        *,
        url_contains: str | None = None,
        url_regex: str | None = None,
        predicate: Callable[[CapturedResponse], bool] | None = None,
        timeout_s: float = 30.0,
    ) -> CapturedResponse:
        """阻塞等到首条匹配 response；语义同 ``wait_for_request``。"""
        return self._wait_for_event(
            "response",
            capture=_capture_response,
            url_contains=url_contains,
            url_regex=url_regex,
            predicate=predicate,
            timeout_s=timeout_s,
        )

    def _wait_for_event(
        self,
        event: str,
        *,
        capture: Callable[[Any], Any],
        url_contains: str | None,
        url_regex: str | None,
        predicate: Callable[[Any], bool] | None,
        timeout_s: float,
    ) -> Any:
        if not self._started:
            self.start()
        url_re = _compile_url_regex(url_regex)
        timeout_ms = max(1, int(timeout_s * 1000))

        def _pred(raw: Any) -> bool:
            captured = capture(raw)
            if not _match_url(
                captured.url, url_contains=url_contains, url_re=url_re
            ):
                return False
            if predicate is not None and not predicate(captured):
                return False
            return True

        try:
            raw = self._page.wait_for_event(
                event, predicate=_pred, timeout=timeout_ms
            )
        except Exception as exc:
            if _is_timeout_exc(exc):
                raise BrowserListenTimeout(
                    f"wait_for_{event} 超时（{timeout_s}s）"
                    f" url_contains={url_contains!r} url_regex={url_regex!r}"
                ) from exc
            raise
        return capture(raw)

    def _add_sub(self, kind: str, callback: Callable, **filters: Any) -> str:
        url_regex = filters.get("url_regex")
        filters["url_re"] = _compile_url_regex(url_regex)
        lid = uuid.uuid4().hex
        self._subs[lid] = (kind, callback, filters)
        return lid

    def _dispatch(self, kind: str, captured: Any) -> None:
        for sub_kind, cb, filters in list(self._subs.values()):
            if sub_kind != kind:
                continue
            if not _match_url(
                captured.url,
                url_contains=filters.get("url_contains"),
                url_re=filters.get("url_re"),
            ):
                continue
            pred = filters.get("predicate")
            if pred is not None and not pred(captured):
                continue
            try:
                cb(captured)
            except Exception:
                _LOG.exception("NetworkListener %s 回调失败（已隔离，继续分发）", kind)

    def _on_pw_request(self, req: Any) -> None:
        """Playwright request 入口：快照后分发。"""
        self._dispatch("request", _capture_request(req))

    def _on_pw_response(self, resp: Any) -> None:
        """Playwright response 入口：快照后分发。"""
        self._dispatch("response", _capture_response(resp))
