"""拼多多：把公共 ``taskhub_browser`` 的 Cookie 能力适配成 ``.pdd_session.json``。

职责
----
- 解析 DevTools 里的 Cookie 头（字符串）或通过 CDP 从真实 Chrome 拉 Cookie
- 只保留 ``pinduoduo.com`` 域下的 Cookie（防止把别的站点凭据写进 Session）
- 校验登录态必需的 Cookie（``PASS_ID``），缺了就直接报错，不写出半残 Session

为什么单独一层
--------------
公共逻辑全在 ``taskhub_browser``（解析 Cookie 头、CDP 拉取、组装 payload）。
本模块只做「拼多多业务适配」：域名过滤、必需 Cookie、补 ``domain`` / ``api_base``。
与 ``doudian/session/import_cookies.py``、``kwaixiaodian/session/import_cookies.py``
结构一致，方便同事对照。

标准库 / 第三方依赖
------------------
"""

from __future__ import annotations

# json：把 payload 写成 Session JSON。
import json

# os：读 ``PDD_DOMAIN`` / ``PDD_API_BASE`` / ``PDD_CHROME_CDP``。
import os

# Path：Session 目标路径。
from pathlib import Path

# typing：Cookie 字典的类型标注。
from typing import Any

from taskhub_browser import (
    BrowserSessionError,
    build_session_payload,
    fetch_cookies_via_cdp,
    format_cdp_setup_help as browser_format_cdp_setup_help,
)
from taskhub_browser.cookies import (
    filter_cookies_by_domain,
    parse_cookie_header as browser_parse_cookie_header,
)

from ..client import (
    DEFAULT_API_BASE,
    DEFAULT_DOMAIN,
    DEFAULT_SESSION_PATH,
    REQUIRED_COOKIE_NAMES,
    TOKEN_COOKIE_NAME,
)

# 域名过滤关键字：mms.pinduoduo.com / mobile.yangkeduo.com 都命中 pinduoduo.com。
_DOMAIN_FILTER = "pinduoduo.com"

# 只给 Cookie 头（没有 domain 信息）时的默认域。
# 注意用 ``.pinduoduo.com`` 而不是 mms 子域，这样同一份 Cookie 可复用于
# 「素材中心 / 商品发布 / 数据中心」等不同子路径的接口。
_DEFAULT_COOKIE_DOMAIN = ".pinduoduo.com"

_REQUIRED = list(REQUIRED_COOKIE_NAMES)


class SessionImportError(Exception):
    """拼多多 Session 导入失败（缺必需 Cookie / CDP 连不上等）。"""


def format_cdp_setup_help() -> str:
    """拼多多场景下的 CDP 使用说明（复述公共包的提示 + 本包 CLI 名）。"""
    return browser_format_cdp_setup_help(cookie_cli_hint="python -m pdd session import-cookie")


def parse_cookie_header(header: str) -> list[dict[str, Any]]:
    """解析 Cookie 头字符串，默认 domain=``.pinduoduo.com``。"""
    try:
        return browser_parse_cookie_header(header, default_domain=_DEFAULT_COOKIE_DOMAIN)
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc


def filter_pdd_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只保留 pinduoduo.com 域 Cookie。"""
    return filter_cookies_by_domain(cookies, _DOMAIN_FILTER)


def cookies_to_session_payload(
    cookies: list[dict[str, Any]],
    *,
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
) -> dict[str, Any]:
    """组装与 ``PddClient.save_session`` 完全同结构的 payload。

    校验由公共包 ``build_session_payload`` 完成：缺 ``PASS_ID`` 时抛
    ``SessionImportError``，避免写出一个「看着有文件、其实没登录」的 Session。
    """
    try:
        base = build_session_payload(
            cookies,
            domain_filter=_DOMAIN_FILTER,
            token_cookie_name=TOKEN_COOKIE_NAME,
            required_cookie_names=_REQUIRED,
            source="pdd",
        )
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc
    return {
        "domain": domain,
        "api_base": api_base.rstrip("/"),
        "token": base.get("token"),
        "cookies": base.get("cookies") or [],
    }


def write_session_payload(payload: dict[str, Any], path: str | Path) -> Path:
    """把 payload 写盘，返回实际路径。

    先建父目录：Session 路径可能来自 ``--session``（例如 ``pdd/.tmp/x.json``），
    父目录不存在时直接写会抛 ``FileNotFoundError``，对使用者不友好。
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def _resolve_domain(domain: str | None) -> str:
    return (domain or os.getenv("PDD_DOMAIN", "")).strip() or DEFAULT_DOMAIN


def _resolve_api_base(api_base: str | None) -> str:
    return (api_base or os.getenv("PDD_API_BASE", "")).strip() or DEFAULT_API_BASE


def import_cookie_header(
    header: str,
    *,
    session_path: str | Path | None = None,
    domain: str | None = None,
    api_base: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """DevTools Cookie 头 → ``.pdd_session.json``（推荐路径，最省事）。"""
    raw = parse_cookie_header(header)
    payload = cookies_to_session_payload(
        raw,
        domain=_resolve_domain(domain),
        api_base=_resolve_api_base(api_base),
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload


def import_browser_session(
    *,
    cdp_url: str | None = None,
    session_path: str | Path | None = None,
    domain: str | None = None,
    api_base: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """通过 CDP 从已登录的 Chrome 拉 Cookie → ``.pdd_session.json``。

    ``cdp_url`` 缺省时读 ``PDD_CHROME_CDP``；再缺省由公共包按默认 9222 端口处理。
    """
    cdp = (cdp_url or os.getenv("PDD_CHROME_CDP", "")).strip()
    try:
        raw = fetch_cookies_via_cdp(cdp)
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc
    payload = cookies_to_session_payload(
        filter_pdd_cookies(raw),
        domain=_resolve_domain(domain),
        api_base=_resolve_api_base(api_base),
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload
