"""通用浏览器 Session：组装 / 读写 JSON。

职责
----
把 cookie 列表写成可复用的 session 文件（不含业务 api_base）。
业务包（如 bianjie）可再包装自己的字段。

标准库
------
- json / pathlib：落盘
- typing：标注
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .cookies import (
    BrowserSessionError,
    filter_cookies_by_domain,
    normalize_cookie_list,
    parse_cookie_header,
)
from .cdp import fetch_cookies_via_cdp


def build_session_payload(
    cookies: list[dict[str, Any]],
    *,
    domain_filter: str | None = None,
    token_cookie_name: str | None = "BI-token",
    required_cookie_names: list[str] | None = None,
    source: str = "unknown",
) -> dict[str, Any]:
    """组装通用 session dict。

    domain_filter：若给定，只保留 domain 含该片段的 cookie；
    若 cookie 已带目标 domain（如解析头时写入），应能匹配。
    """
    if domain_filter:
        filtered = filter_cookies_by_domain(cookies, domain_filter)
    else:
        filtered = normalize_cookie_list(cookies)

    if not filtered:
        raise BrowserSessionError(
            f"过滤后无 Cookie"
            + (f"（domain_filter={domain_filter!r}）" if domain_filter else "")
        )

    names = {c["name"] for c in filtered}
    required = list(required_cookie_names or [])
    for req in required:
        if req not in names:
            raise BrowserSessionError(f"缺少必需 Cookie: {req}")

    token = None
    if token_cookie_name:
        if token_cookie_name not in names:
            raise BrowserSessionError(f"缺少 token Cookie: {token_cookie_name}")
        token = next(c["value"] for c in filtered if c["name"] == token_cookie_name)

    return {
        "cookies": filtered,
        "token": token,
        "meta": {
            "source": source,
            "domain_filter": domain_filter,
            "token_cookie_name": token_cookie_name,
        },
    }


def write_session(payload: dict[str, Any], path: str | Path) -> Path:
    """写入 JSON（等同凭证，勿提交仓库）。"""
    target = Path(path)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


def load_session(path: str | Path) -> dict[str, Any]:
    """读取通用 session JSON。"""
    target = Path(path)
    if not target.is_file():
        raise BrowserSessionError(f"session 文件不存在: {target}")
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise BrowserSessionError("session 文件内容不是 JSON 对象")
    return data


def import_from_cookie_header(
    header: str,
    *,
    out: str | Path,
    domain_filter: str,
    default_domain: str | None = None,
    token_cookie_name: str | None = "BI-token",
    required_cookie_names: list[str] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Cookie 头 → 通用 session 文件。"""
    domain = default_domain or f".{domain_filter.lstrip('.')}"
    raw = parse_cookie_header(header, default_domain=domain)
    payload = build_session_payload(
        raw,
        domain_filter=domain_filter,
        token_cookie_name=token_cookie_name,
        required_cookie_names=required_cookie_names,
        source="cookie-header",
    )
    path = write_session(payload, out)
    return path, payload


def import_from_cdp(
    cdp_url: str,
    *,
    out: str | Path,
    domain_filter: str,
    token_cookie_name: str | None = "BI-token",
    required_cookie_names: list[str] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """CDP → 通用 session 文件。"""
    raw = fetch_cookies_via_cdp(cdp_url)
    payload = build_session_payload(
        raw,
        domain_filter=domain_filter,
        token_cookie_name=token_cookie_name,
        required_cookie_names=required_cookie_names,
        source="cdp",
    )
    path = write_session(payload, out)
    return path, payload
