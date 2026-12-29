# -*- coding: utf-8 -*-
"""天猫：把 browser 公共包的 Cookie/Session 适配成 ``.tmall_session.json``。

职责
----
- 调用 ``browser`` 解析 Cookie 头或 CDP 拉 Cookie
- 补上天猫字段：domain / api_base
- 校验登录态 Cookie（``cookie2`` / ``_tb_token_`` / ``unb`` 至少一个）

公共逻辑在 ``taskhub_browser``；本模块只做业务适配（对齐 doudian.session.import_cookies）。
"""

from __future__ import annotations

# json：写 session 文件 / 解析影刀 JSON。
import json

# os：读 TMALL_* 默认配置。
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
    LOGIN_COOKIE_CANDIDATES,
    TOKEN_COOKIE_NAME,
)

# 浏览器 Cookie domain 多为 .taobao.com / .tmall.com。
_DOMAIN_FILTERS = ("taobao.com", "tmall.com")
_DEFAULT_COOKIE_DOMAIN = ".taobao.com"


class SessionImportError(Exception):
    """天猫 Session 导入失败（缺 cookie / CDP 等）。"""


def format_cdp_setup_help() -> str:
    """天猫场景 CDP 说明。"""
    return browser_format_cdp_setup_help(
        cookie_cli_hint="python -m tmall session import-cookie"
    )


def parse_cookie_header(header: str) -> list[dict[str, Any]]:
    """解析 Cookie 头，默认 domain=.taobao.com。"""
    try:
        return browser_parse_cookie_header(
            header, default_domain=_DEFAULT_COOKIE_DOMAIN
        )
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc


def filter_tmall_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只保留 taobao.com / tmall.com 域 Cookie。"""
    kept: list[dict[str, Any]] = []
    for filt in _DOMAIN_FILTERS:
        kept.extend(filter_cookies_by_domain(cookies, filt))
    # 按 name+domain+path 去重，避免两次 filter 重复。
    seen: set[tuple[str, str, str]] = set()
    out: list[dict[str, Any]] = []
    for item in kept:
        key = (
            str(item.get("name") or ""),
            str(item.get("domain") or ""),
            str(item.get("path") or "/"),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _has_login_cookie(cookies: list[dict[str, Any]]) -> bool:
    names = {str(c.get("name") or "") for c in cookies}
    return any(n in names for n in LOGIN_COOKIE_CANDIDATES)


def _pick_token(cookies: list[dict[str, Any]]) -> str | None:
    by_name = {str(c.get("name") or ""): str(c.get("value") or "") for c in cookies}
    for name in LOGIN_COOKIE_CANDIDATES:
        if by_name.get(name):
            return by_name[name]
    return None


def cookies_to_session_payload(
    cookies: list[dict[str, Any]],
    *,
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
) -> dict[str, Any]:
    """组装 TmallClient.save_session 同结构。

    调用方应已 ``filter_tmall_cookies``（保留 taobao.com + tmall.com）。
    此处 **禁止** 再 ``domain_filter=taobao.com``：否则 sell.publish 域 Cookie
    被丢掉——浏览器 ``page.request`` 探活能过，``requests`` 打发布站却
    ``sessionExpired``（关页后上架起不来）。
    """
    if not _has_login_cookie(cookies):
        raise SessionImportError(
            "Cookie 缺少 cookie2 / _tb_token_ / unb；"
            "请从已登录的千牛或 myseller 导出完整 Cookie（含 HttpOnly）"
        )
    try:
        # domain_filter=None：保留入参全部 cookie（含 .tmall.com / 发布站）。
        base = build_session_payload(
            cookies,
            domain_filter=None,
            token_cookie_name=TOKEN_COOKIE_NAME,
            required_cookie_names=[],  # 已在上方做多候选校验
            source="tmall",
        )
    except BrowserSessionError:
        # cookie2 可能不叫这个名；降级手工组装，仍保留完整列表。
        base = {
            "token": _pick_token(cookies),
            "cookies": cookies,
            "source": "tmall",
        }
    token = base.get("token") or _pick_token(base.get("cookies") or cookies)
    kept = list(base.get("cookies") or cookies)
    return {
        "domain": domain,
        "api_base": api_base.rstrip("/"),
        "token": token,
        "cookies": kept,
    }

def write_session_payload(payload: dict[str, Any], path: str | Path) -> Path:
    """写入天猫 Session JSON。"""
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
    """Cookie 头 → ``.tmall_session.json``。"""
    raw = parse_cookie_header(header)
    payload = cookies_to_session_payload(
        raw,
        domain=domain or os.getenv("TMALL_DOMAIN", "").strip() or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("TMALL_API_BASE", "").strip()
        or DEFAULT_API_BASE,
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload


def normalize_cookie_input(cookie: Any) -> list[dict[str, Any]]:
    """把字符串 / JSON 路径 / 列表 / ``{cookies:[...]}`` 统一成 cookie dict 列表。"""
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
        # 头字符串：含任一登录候选即按头解析。
        if any(f"{name}=" in text for name in LOGIN_COOKIE_CANDIDATES):
            return parse_cookie_header(text)
        if "=" in text and ";" in text:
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
    """Cookie 头 / JSON 文件 / ``{cookies:[]}`` / 列表 → Session。"""
    raw = normalize_cookie_input(cookie)
    payload = cookies_to_session_payload(
        raw,
        domain=domain or os.getenv("TMALL_DOMAIN", "").strip() or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("TMALL_API_BASE", "").strip()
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
    """CDP → ``.tmall_session.json``。"""
    cdp = (cdp_url or os.getenv("TMALL_CHROME_CDP", "")).strip()
    try:
        raw = fetch_cookies_via_cdp(cdp)
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc
    filtered = filter_tmall_cookies(raw)
    payload = cookies_to_session_payload(
        filtered,
        domain=domain or os.getenv("TMALL_DOMAIN", "").strip() or DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("TMALL_API_BASE", "").strip()
        or DEFAULT_API_BASE,
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload
