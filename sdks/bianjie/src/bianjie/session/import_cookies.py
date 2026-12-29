"""边界 BI：把 browser 公共包的 Cookie/Session 适配成 `.bianjie_session.json`。

职责
----
- 调用 `browser` 解析 Cookie 头或 CDP 拉 Cookie
- 补上 BI 专用字段：domain / api_base / plugs_base
- 校验 BI-token、rsid（业务必需）

公共逻辑在 `taskhub_browser`；本模块只做业务适配。
"""

from __future__ import annotations

# json：写 BI session 文件。
import json

# os：读 BIANJIE_* 默认配置。
import os

# typing：Cookie / payload。
from typing import Any

# Path：session 路径。
from pathlib import Path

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

from ..client import DEFAULT_SESSION_PATH
from ..demand import DEFAULT_PLUGS_BASE

_DEFAULT_DOMAIN = "waai.ecbis.cn"
_DEFAULT_API_BASE = "https://biprodapi.ecbis.cn/prod"
_DOMAIN_FILTER = "ecbis.cn"
_REQUIRED = ["BI-token", "rsid"]


class SessionImportError(Exception):
    """BI Session 导入失败（缺 cookie / CDP 等）。"""


def format_cdp_setup_help() -> str:
    """BI 场景 CDP 说明（CLI 指向 bianjie import-cookie）。"""
    return browser_format_cdp_setup_help(
        cookie_cli_hint="python -m bianjie session import-cookie"
    )


def parse_cookie_header(header: str) -> list[dict[str, Any]]:
    """解析 Cookie 头，默认 domain=.ecbis.cn。"""
    try:
        return browser_parse_cookie_header(header, default_domain=".ecbis.cn")
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc


def filter_ecbis_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """只保留 ecbis.cn 域 Cookie。"""
    return filter_cookies_by_domain(cookies, _DOMAIN_FILTER)


def cookies_to_session_payload(
    cookies: list[dict[str, Any]],
    *,
    domain: str = _DEFAULT_DOMAIN,
    api_base: str = _DEFAULT_API_BASE,
    plugs_base: str = DEFAULT_PLUGS_BASE,
) -> dict[str, Any]:
    """组装 BianjieClient.save_session 同结构。"""
    try:
        base = build_session_payload(
            cookies,
            domain_filter=_DOMAIN_FILTER,
            token_cookie_name="BI-token",
            required_cookie_names=_REQUIRED,
            source="bianjie",
        )
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc
    return {
        "domain": domain,
        "api_base": api_base.rstrip("/"),
        "plugs_base": plugs_base.rstrip("/"),
        "token": base.get("token"),
        "cookies": base.get("cookies") or [],
    }


def write_session_payload(payload: dict[str, Any], path: str | Path) -> Path:
    """写入 BI Session JSON。"""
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
    plugs_base: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Cookie 头 → `.bianjie_session.json`。"""
    raw = parse_cookie_header(header)
    payload = cookies_to_session_payload(
        raw,
        domain=domain or os.getenv("BIANJIE_DOMAIN", "").strip() or _DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("BIANJIE_API_BASE", "").strip()
        or _DEFAULT_API_BASE,
        plugs_base=plugs_base
        or os.getenv("BIANJIE_PLUGS_BASE", "").strip()
        or DEFAULT_PLUGS_BASE,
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
    plugs_base: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """CDP → `.bianjie_session.json`。"""
    cdp = (cdp_url or os.getenv("BIANJIE_CHROME_CDP", "")).strip()
    try:
        raw = fetch_cookies_via_cdp(cdp)
    except BrowserSessionError as exc:
        raise SessionImportError(str(exc)) from exc
    payload = cookies_to_session_payload(
        raw,
        domain=domain or os.getenv("BIANJIE_DOMAIN", "").strip() or _DEFAULT_DOMAIN,
        api_base=api_base
        or os.getenv("BIANJIE_API_BASE", "").strip()
        or _DEFAULT_API_BASE,
        plugs_base=plugs_base
        or os.getenv("BIANJIE_PLUGS_BASE", "").strip()
        or DEFAULT_PLUGS_BASE,
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return path, payload
