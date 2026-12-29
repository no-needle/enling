# -*- coding: utf-8 -*-
"""抖店真实浏览器登录态：CDP 附着 → 判定/等待登录 → 同步 Session。

对照影刀
--------
本模块负责 CDP 附着与登录态判定/落盘。手机号短信登录 UI 在
``phone_login`` + ``taskhub_sms``（对照影刀 process34/37）；业务侧请优先调用
包内公共 ``auth.ensure_login`` / ``auth.switch_shop``（上架
``DoudianPublishBrowser.wait_until_logged_in`` 亦委托前者）。

本模块步骤：

1. 附着调试 Chrome（Playwright ``connect_over_cdp``）
2. 可选导航到商家后台
3. 用 Cookie + URL 判定是否已登录
4. 把 Cookie 写入 ``.doudian_session.json``
5. ``keepalive``：刷新页面后再次同步

知识点
------
- CDP：不关闭用户浏览器，只读 Cookie / 驱动已有页
- ``sessionid``：抖店登录 Cookie；缺则未登录
- passport / login URL：未登录跳转特征

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读 DOUDIAN_CHROME_CDP。
import os

# time：轮询等待。
import time

# Path：Session 路径。
from pathlib import Path

# typing：结果摘要。
from typing import Any

from taskhub_browser import BrowserSessionError, fetch_cookies_via_cdp
from taskhub_browser.cdp import format_cdp_setup_help as browser_format_cdp_setup_help

from ..client import (
    DEFAULT_API_BASE,
    DEFAULT_DOMAIN,
    DEFAULT_SESSION_PATH,
    DoudianClient,
    SessionExpiredError,
    TOKEN_COOKIE_NAME,
)
from ..session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    write_session_payload,
)

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from taskhub_browser.rpa import rpa_action

# 默认打开商家后台首页（对齐影刀登录流程 / process61 入口）。
DEFAULT_HOME_URL = "https://fxg.jinritemai.com/ffa/mshop/homepage/index"
DEFAULT_LOGIN_URL = "https://fxg.jinritemai.com/login/common"

# URL 子串：出现则视为仍在登录相关页。
_LOGIN_URL_HINTS = (
    "passport",
    "/login",
    "sso/login",
    "account/login",
)

__all__ = [
    "DEFAULT_HOME_URL",
    "DEFAULT_LOGIN_URL",
    "BrowserLoginError",
    "cookies_indicate_logged_in",
    "url_looks_like_login",
    "resolve_cdp_url",
    "resolve_home_url",
    "ensure_browser_login",
    "prepare_publish_browser",
    "keepalive_browser_session",
    "sync_session_from_cdp_once",
]


class BrowserLoginError(Exception):
    """浏览器登录/保活失败。"""


def resolve_cdp_url(cdp_url: str | None = None) -> str:
    """优先参数，其次 ``CHROME_CDP`` / ``DOUDIAN_CHROME_CDP``，再回落全局默认。"""
    # 与全应用约定对齐：taskhub_core.defaults.resolve_cdp_url
    from taskhub_core.defaults import resolve_cdp_url as _resolve

    return _resolve(cdp_url, os.getenv("DOUDIAN_CHROME_CDP"))


def resolve_home_url(home_url: str | None = None) -> str:
    """优先参数，其次 ``DOUDIAN_HOME_URL``，再商家后台首页常量。"""
    raw = (home_url or os.getenv("DOUDIAN_HOME_URL") or DEFAULT_HOME_URL).strip()
    return raw or DEFAULT_HOME_URL


def cookies_indicate_logged_in(cookies: list[dict[str, Any]]) -> bool:
    """是否具备抖店登录 Cookie（``sessionid`` 非空）。"""
    for item in cookies:
        if str(item.get("name") or "") != TOKEN_COOKIE_NAME:
            continue
        if str(item.get("value") or "").strip():
            return True
    return False


def url_looks_like_login(url: str) -> bool:
    """当前页是否像登录/通行证页。"""
    u = (url or "").lower()
    return any(h in u for h in _LOGIN_URL_HINTS)


def _format_cdp_help() -> str:
    return browser_format_cdp_setup_help(
        cookie_cli_hint="python -m doudian session import-cookie"
    )


def _connect_and_prepare(
    cdp: str,
    *,
    home_url: str,
    navigate: bool,
    reload: bool,
) -> tuple[Any, Any, Any]:
    """附着 CDP，返回 ``(playwright, browser, page)``；调用方负责停止 playwright。

    取第一个 context 的首页或新建页；可选 navigate / reload。
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover
        raise BrowserLoginError(
            "缺少 playwright。请执行: pip install playwright"
        ) from exc

    pw = sync_playwright().start()
    try:
        browser = pw.chromium.connect_over_cdp(cdp)
    except Exception as exc:
        pw.stop()
        raise BrowserLoginError(
            f"无法连接 CDP {cdp!r}。\n{_format_cdp_help()}\n原始错误: {exc}"
        ) from exc

    contexts = list(browser.contexts)
    if not contexts:
        browser.close()
        pw.stop()
        raise BrowserLoginError("CDP 浏览器没有可用 context，请先打开网页。")

    context = contexts[0]
    pages = list(context.pages)
    page = pages[0] if pages else context.new_page()

    try:
        if navigate and home_url:
            rpa_action(page.goto, home_url, wait_until="domcontentloaded", timeout=60_000)
        elif reload:
            rpa_action(page.reload, wait_until="domcontentloaded", timeout=60_000)
    except Exception as exc:
        browser.close()
        pw.stop()
        raise BrowserLoginError(f"导航/刷新失败: {exc}") from exc

    return pw, browser, page


def _collect_cookies_from_browser(browser: Any) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for ctx in browser.contexts:
        for c in ctx.cookies():
            collected.append(dict(c))
    return collected


def _sync_payload(
    cookies: list[dict[str, Any]],
    *,
    session_path: Path,
    domain: str,
    api_base: str,
) -> dict[str, Any]:
    try:
        payload = cookies_to_session_payload(
            cookies, domain=domain, api_base=api_base
        )
    except SessionImportError as exc:
        raise BrowserLoginError(str(exc)) from exc
    write_session_payload(payload, session_path)
    return payload


def prepare_publish_browser(
    *,
    cdp_url: str | None = None,
    session_path: str | Path | None = None,
    home_url: str | None = None,
    timeout_sec: float | None = None,
    poll_sec: float = 3,
    auto_launch: bool = True,
) -> dict[str, Any]:
    """上架前置：附着/拉起**日常 Chrome** → 等待登录 → Session 落盘。

    顺序对齐业务约定「先开浏览器、走登录，再上架」：
    1. ``ensure_chrome_cdp``：优先连已有 CDP；否则用系统默认 ``User Data``
       （人工用过的配置）带调试口拉起——**不开空白新 profile**
    2. ``ensure_browser_login``：打开商家后台，等人完成手机号/验证码/选店

    若日常 Chrome 已开且无调试口：会提示先完全退出再重试。
    """
    from taskhub_browser import ChromeLaunchError, ensure_chrome_cdp

    cdp = resolve_cdp_url(cdp_url)
    if not cdp:
        raise BrowserLoginError("未设置 CDP。\n" + _format_cdp_help())
    home = resolve_home_url(home_url)

    try:
        # prefer_default_profile=True：复用日常登录态，不用仓库旁空白目录
        chrome = ensure_chrome_cdp(
            cdp,
            auto_launch=auto_launch,
            prefer_default_profile=True,
        )
    except ChromeLaunchError as exc:
        raise BrowserLoginError(str(exc)) from exc

    # 上架等人登录默认更宽：环境变量 DOUDIAN_LOGIN_TIMEOUT_SEC，否则 600s
    if timeout_sec is None:
        raw = (os.getenv("DOUDIAN_LOGIN_TIMEOUT_SEC") or "").strip()
        timeout_sec = float(raw) if raw else 600.0

    login = ensure_browser_login(
        cdp_url=cdp,
        session_path=session_path,
        home_url=home,
        timeout_sec=float(timeout_sec),
        poll_sec=poll_sec,
        navigate=True,
    )
    return {
        "ok": True,
        "cdp_url": cdp,
        "chrome": chrome,
        "login": login,
    }


def ensure_browser_login(
    *,
    cdp_url: str | None = None,
    session_path: str | Path | None = None,
    home_url: str | None = None,
    timeout_sec: float = 180,
    poll_sec: float = 3,
    navigate: bool = True,
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
) -> dict[str, Any]:
    """等待真实浏览器进入已登录态，并写入 Session 文件。

    典型场景：影刀 process8 正在同一 Chrome 里完成短信登录；
    本函数轮询直到出现 ``sessionid`` 且当前 URL 不像登录页。

    :return: 摘要 dict（path / logged_in / final_url / cookie 数等）
    """
    cdp = resolve_cdp_url(cdp_url)
    if not cdp:
        raise BrowserLoginError("未设置 CDP。\n" + _format_cdp_help())
    home = resolve_home_url(home_url)

    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    deadline = time.time() + max(1.0, float(timeout_sec))
    last_url = ""
    last_n = 0

    pw, browser, page = _connect_and_prepare(
        cdp, home_url=home, navigate=navigate, reload=False
    )
    try:
        while True:
            cookies = _collect_cookies_from_browser(browser)
            last_n = len(cookies)
            try:
                last_url = page.url or ""
            except Exception:
                last_url = ""

            logged = cookies_indicate_logged_in(cookies) and not url_looks_like_login(
                last_url
            )
            if logged:
                payload = _sync_payload(
                    cookies,
                    session_path=path,
                    domain=domain,
                    api_base=api_base,
                )
                return {
                    "ok": True,
                    "path": str(path),
                    "final_url": last_url,
                    "cookie_count": len(payload.get("cookies") or []),
                    "token_present": bool(payload.get("token")),
                    "mode": "ensure-login",
                }

            if time.time() >= deadline:
                raise BrowserLoginError(
                    "等待登录超时：浏览器中仍无有效 sessionid，"
                    "或仍停留在登录页。请先用影刀完成抖店登录（手机号/验证码/选店），"
                    f"再重试。last_url={last_url!r} cookies={last_n}"
                )
            time.sleep(max(0.5, float(poll_sec)))
            # 轮询中可轻刷新 Cookie（不强制 reload，避免打断影刀填表）
    finally:
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass


def keepalive_browser_session(
    *,
    cdp_url: str | None = None,
    session_path: str | Path | None = None,
    home_url: str = DEFAULT_HOME_URL,
    refresh_fx_token: bool = True,
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
) -> dict[str, Any]:
    """保活：刷新商家页 → 确认仍登录 → 同步 Cookie（可选刷 ``__token``）。

    对齐「影刀定时打开抖店已登录标签并刷新」；真登录态在浏览器，Session 文件为副本。
    """
    cdp = resolve_cdp_url(cdp_url)
    if not cdp:
        raise BrowserLoginError("未设置 CDP。\n" + _format_cdp_help())

    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH

    # 先导航刷新，再单独拉 Cookie（fetch_cookies 会再连一次 CDP，简单可靠）
    pw, browser, page = _connect_and_prepare(
        cdp, home_url=home_url, navigate=True, reload=False
    )
    final_url = ""
    try:
        time.sleep(1.5)
        try:
            final_url = page.url or ""
        except Exception:
            final_url = home_url
        cookies = _collect_cookies_from_browser(browser)
    finally:
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass

    if url_looks_like_login(final_url) or not cookies_indicate_logged_in(cookies):
        raise BrowserLoginError(
            "保活失败：浏览器已掉登录（URL 像登录页或缺少 sessionid）。"
            "请重新跑影刀「抖店登录」。"
            f" final_url={final_url!r}"
        )

    payload = _sync_payload(
        cookies, session_path=path, domain=domain, api_base=api_base
    )
    summary: dict[str, Any] = {
        "ok": True,
        "path": str(path),
        "final_url": final_url,
        "cookie_count": len(payload.get("cookies") or []),
        "mode": "keepalive",
        "fx_token_ok": None,
    }

    if refresh_fx_token:
        client = DoudianClient(domain=domain, api_base=api_base)
        client.load_session(path)
        try:
            token = client.refresh_fx_token()
            summary["fx_token_ok"] = True
            summary["fx_token_masked"] = (
                f"{token[:6]}...{token[-6:]}" if len(token) > 12 else "***"
            )
        except SessionExpiredError as exc:
            summary["fx_token_ok"] = False
            summary["fx_token_error"] = str(exc)
            # Cookie 同步已成功；__token 失败仍返回 ok=True，但带警告字段

    return summary


def sync_session_from_cdp_once(
    *,
    cdp_url: str | None = None,
    session_path: str | Path | None = None,
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
) -> dict[str, Any]:
    """只拉一次 Cookie 并落盘（不导航）。影刀登完立刻同步时用。"""
    cdp = resolve_cdp_url(cdp_url)
    if not cdp:
        raise BrowserLoginError("未设置 CDP。\n" + _format_cdp_help())
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    try:
        cookies = fetch_cookies_via_cdp(cdp)
    except (BrowserSessionError, RuntimeError) as exc:
        raise BrowserLoginError(str(exc)) from exc
    if not cookies_indicate_logged_in(cookies):
        raise BrowserLoginError(
            "CDP Cookie 中无 sessionid，请确认影刀浏览器已登录抖店。"
        )
    payload = _sync_payload(
        cookies, session_path=path, domain=domain, api_base=api_base
    )
    return {
        "ok": True,
        "path": str(path),
        "cookie_count": len(payload.get("cookies") or []),
        "mode": "sync-once",
    }
