"""Cookie 字符串解析与按域名过滤。

职责
----
与具体业务无关：把 DevTools 复制的 Cookie 头变成结构化列表，
或按 domain 子串过滤 CDP 拉到的 cookies。

标准库
------
- typing：标注
"""

from __future__ import annotations

from typing import Any


class BrowserSessionError(Exception):
    """浏览器 Session / Cookie 处理失败。"""


def parse_cookie_header(
    header: str,
    *,
    default_domain: str = "",
    default_path: str = "/",
) -> list[dict[str, Any]]:
    """解析 `a=1; b=2` 或 `Cookie: a=1; b=2`。

    default_domain：请求头通常无 Domain；调用方可传入如 `.ecbis.cn`。
    """
    text = (header or "").strip()
    if not text:
        raise BrowserSessionError("Cookie 字符串为空")
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    cookies: list[dict[str, Any]] = []
    for part in text.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        name, value = name.strip(), value.strip()
        if not name:
            continue
        cookies.append(
            {
                "name": name,
                "value": value,
                "domain": default_domain,
                "path": default_path,
            }
        )
    if not cookies:
        raise BrowserSessionError("未能从字符串解析出任何 name=value Cookie")
    return cookies


def filter_cookies_by_domain(
    cookies: list[dict[str, Any]],
    domain_filter: str,
) -> list[dict[str, Any]]:
    """保留 domain 包含 domain_filter 的项（大小写不敏感）；规整字段。"""
    needle = (domain_filter or "").strip().lower()
    if not needle:
        raise BrowserSessionError("domain_filter 不能为空")
    out: list[dict[str, Any]] = []
    for item in cookies:
        domain = str(item.get("domain") or "")
        if needle not in domain.lower():
            # 请求头导入时常无 default_domain；若为空则在调用方先设好
            if domain:
                continue
            # domain 为空：仅当 default 场景下整表都无 domain 时由调用方不过滤；
            # 这里跳过空 domain，避免误收全站无关 cookie。
            continue
        name = item.get("name")
        value = item.get("value")
        if not name or value is None:
            continue
        out.append(
            {
                "name": str(name),
                "value": str(value),
                "domain": domain,
                "path": str(item.get("path") or "/"),
            }
        )
    return out


def normalize_cookie_list(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """规整 name/value/domain/path，不做域名过滤。"""
    out: list[dict[str, Any]] = []
    for item in cookies:
        name = item.get("name")
        value = item.get("value")
        if not name or value is None:
            continue
        out.append(
            {
                "name": str(name),
                "value": str(value),
                "domain": str(item.get("domain") or ""),
                "path": str(item.get("path") or "/"),
            }
        )
    return out
