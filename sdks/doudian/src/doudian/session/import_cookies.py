"""抖店：把 browser 公共包的 Cookie/Session 适配成 `.doudian_session.json`。

职责
----
- 调用 `browser` 解析 Cookie 头或 CDP 拉 Cookie
- 补上抖店字段：domain / api_base
- 校验 sessionid（登录态必需；ttwid 建议有但不强制）

公共逻辑在 `taskhub_browser`；本模块只做业务适配（对齐 bianjie.session.import_cookies）。
"""

from __future__ import annotations

# json：写 session 文件。
import json

# os：读 DOUDIAN_* 默认配置。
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
    TOKEN_COOKIE_NAME,
)

# 浏览器 Cookie 的 domain 多为 .jinritemai.com / .bytedance.com；
# 过滤时用短片段，避免漏掉子域。
_DOMAIN_FILTER = "jinritemai.com"
_DEFAULT_COOKIE_DOMAIN = ".jinritemai.com"
_REQUIRED = [TOKEN_COOKIE_NAME]


class SessionImportError(Exception):
    """抖店 Session 导入失败（缺 cookie / CDP 等）。"""


def format_cdp_setup_help() -> str:
    """抖店场景 CDP 说明（CLI 指向 doudian import-cookie）。"""
    return browser_format_cdp_setup_help(
        cookie_cli_hint="python -m doudian session import-cookie"
    )


def parse_cookie_header(header: str) -> list[dict[str, Any]]:
    """解析 Cookie 头，默认 domain=.jinritemai.com。"""
    try:
        return browser_parse_cookie_header(
            header, default_domain=_DEFAULT_COOKIE_DOMAIN
        )
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc


def filter_doudian_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只保留 jinritemai.com 域 Cookie。

    注意：从 Cookie 头导入时，每条都已带 default_domain，过滤后仍会留下。
    从 CDP 导入时，用域名过滤丢掉无关站 Cookie。
    """
    return filter_cookies_by_domain(cookies, _DOMAIN_FILTER)


def cookies_to_session_payload(
    cookies: list[dict[str, Any]],
    *,
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
) -> dict[str, Any]:
    """组装 DoudianClient.save_session 同结构。"""
    try:
        base = build_session_payload(
            cookies,
            domain_filter=_DOMAIN_FILTER,
            token_cookie_name=TOKEN_COOKIE_NAME,
            required_cookie_names=_REQUIRED,
            source="doudian",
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
    """写入抖店 Session JSON。"""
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
    """Cookie 头 → `.doudian_session.json`。"""
    raw = parse_cookie_header(header)
    payload = cookies_to_session_payload(
        raw,
        domain=domain or os.getenv("DOUDIAN_DOMAIN", "").strip() or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("DOUDIAN_API_BASE", "").strip()
        or DEFAULT_API_BASE,
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload


def normalize_cookie_input(cookie: Any) -> list[dict[str, Any]]:
    """把字符串 / JSON 路径 / 列表 / ``{cookies:[...]}`` 统一成 cookie dict 列表。

    影刀「保存 Cookie」产物常是::

        {"url": "...", "cookies": [{"name":"sessionid", "httpOnly":true, ...}, ...]}

    必须按 JSON 解析；``document.cookie`` 读不到 HttpOnly 的 ``sessionid``。
    """
    if cookie is None or cookie == "":
        return []
    if isinstance(cookie, (str, Path)):
        text = str(cookie).strip()
        if not text:
            return []
        path = Path(text)
        if path.is_file() and (
            path.suffix.lower() == ".json" or "cookie" in path.name.lower()
        ):
            data = json.loads(path.read_text(encoding="utf-8"))
            return normalize_cookie_input(data)
        if text.startswith("{") or text.startswith("["):
            return normalize_cookie_input(json.loads(text))
        if "sessionid=" in text:
            return parse_cookie_header(text)
        return []
    if isinstance(cookie, dict):
        if isinstance(cookie.get("cookies"), list):
            return [c for c in cookie["cookies"] if isinstance(c, dict)]
        if cookie.get("name"):
            return [cookie]
        return []
    if isinstance(cookie, list):
        return [c for c in cookie if isinstance(c, dict) and c.get("name")]
    return []


def import_cookies_any(
    cookie: Any,
    *,
    session_path: str | Path | None = None,
    domain: str | None = None,
    api_base: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Cookie 头 / JSON 文件 / ``{cookies:[]}`` / 列表 → Session。

    缺 ``sessionid`` 时抛 ``SessionImportError``。
    """
    raw = normalize_cookie_input(cookie)
    if not any(str(c.get("name") or "") == "sessionid" for c in raw):
        raise SessionImportError(
            "Cookie 缺少 sessionid；请传 get_cookies / cookies JSON（含 HttpOnly），"
            "不要只用 document.cookie"
        )
    payload = cookies_to_session_payload(
        raw,
        domain=domain or os.getenv("DOUDIAN_DOMAIN", "").strip() or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("DOUDIAN_API_BASE", "").strip()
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
    """CDP → `.doudian_session.json`。"""
    cdp = (cdp_url or os.getenv("DOUDIAN_CHROME_CDP", "")).strip()
    try:
        raw = fetch_cookies_via_cdp(cdp)
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc
    # CDP 可能混有多站 Cookie，先按域过滤再组 payload。
    filtered = filter_doudian_cookies(raw)
    payload = cookies_to_session_payload(
        filtered,
        domain=domain or os.getenv("DOUDIAN_DOMAIN", "").strip() or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("DOUDIAN_API_BASE", "").strip()
        or DEFAULT_API_BASE,
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload
