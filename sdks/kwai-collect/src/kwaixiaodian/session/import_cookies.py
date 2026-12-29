"""快手小店：把 browser 公共包的 Cookie/Session 适配成 `.kwaixiaodian_session.json`。

职责
----
- 调用 `browser` 解析 Cookie 头或 CDP 拉 Cookie
- 补上生意通字段：domain / api_base
- 校验 kshop.api_st / kshop.api_ph / did（网关登录态必需）

公共逻辑在 `taskhub_browser`；本模块只做业务适配（对齐 doudian.session.import_cookies）。
"""

from __future__ import annotations

# json：写 session 文件。
import json

# os：读 KWAIXIAODIAN_* 默认配置。
import os

# Path：session 路径。
from pathlib import Path

# typing：Cookie / payload。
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

_DOMAIN_FILTER = "kwaixiaodian.com"
_DEFAULT_COOKIE_DOMAIN = ".kwaixiaodian.com"
_REQUIRED = list(REQUIRED_COOKIE_NAMES)


class SessionImportError(Exception):
    """快手小店 Session 导入失败（缺 cookie / CDP 等）。"""


def format_cdp_setup_help() -> str:
    """生意通场景 CDP 说明。"""
    return browser_format_cdp_setup_help(
        cookie_cli_hint="python -m kwaixiaodian session import-cookie"
    )


def parse_cookie_header(header: str) -> list[dict[str, Any]]:
    """解析 Cookie 头，默认 domain=.kwaixiaodian.com。"""
    try:
        return browser_parse_cookie_header(
            header, default_domain=_DEFAULT_COOKIE_DOMAIN
        )
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc


def filter_kwaixiaodian_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只保留 kwaixiaodian.com 域 Cookie。"""
    return filter_cookies_by_domain(cookies, _DOMAIN_FILTER)


def cookies_to_session_payload(
    cookies: list[dict[str, Any]],
    *,
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
) -> dict[str, Any]:
    """组装 KwaixiaodianClient.save_session 同结构。"""
    try:
        base = build_session_payload(
            cookies,
            domain_filter=_DOMAIN_FILTER,
            token_cookie_name=TOKEN_COOKIE_NAME,
            required_cookie_names=_REQUIRED,
            source="kwaixiaodian",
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
    """写入生意通 Session JSON。"""
    target = Path(path)
    # 首次登录时设备状态目录可能还不存在。
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def import_cookie_header(
    header: str,
    *,
    session_path: str | Path | None = None,
    domain: str | None = None,
    api_base: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Cookie 头 → `.kwaixiaodian_session.json`。"""
    raw = parse_cookie_header(header)
    payload = cookies_to_session_payload(
        raw,
        domain=domain
        or os.getenv("KWAIXIAODIAN_DOMAIN", "").strip()
        or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("KWAIXIAODIAN_API_BASE", "").strip()
        or DEFAULT_API_BASE,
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
    """CDP → `.kwaixiaodian_session.json`。"""
    cdp = (cdp_url or os.getenv("KWAIXIAODIAN_CHROME_CDP", "")).strip()
    try:
        raw = fetch_cookies_via_cdp(cdp)
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc
    filtered = filter_kwaixiaodian_cookies(raw)
    payload = cookies_to_session_payload(
        filtered,
        domain=domain
        or os.getenv("KWAIXIAODIAN_DOMAIN", "").strip()
        or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("KWAIXIAODIAN_API_BASE", "").strip()
        or DEFAULT_API_BASE,
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload
