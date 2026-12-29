# -*- coding: utf-8 -*-
"""从当前自动化页导出天猫 Session（一期：供后续接口上架复用）。

优先 ``page.context.cookies()``；失败再可选 CDP（``import_browser_session``）。
组装复用 ``tmall.session.import_cookies``，不改 common 签名。
"""

from __future__ import annotations

# os：读 TMALL_DOMAIN / TMALL_API_BASE，与 CLI import-cookie 对齐。
import os

# pathlib.Path：Session 落盘路径；与 DEFAULT_SESSION_PATH 统一。
from pathlib import Path

# typing：page / Cookie dict 用 Any，避免强绑 Playwright 类型。
from typing import Any

from ..client import DEFAULT_API_BASE, DEFAULT_DOMAIN, DEFAULT_SESSION_PATH
# 复用业务适配层：过滤域、校验登录 Cookie、写 .tmall_session.json。
# 不改 taskhub_browser 签名；失败统一转 PublishError 给任务层。
from ..session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    filter_tmall_cookies,
    write_session_payload,
)
from .category_page import PublishError


def _cookies_from_page(page: Any) -> list[dict[str, Any]]:
    """从 Playwright page/context 取 Cookie 列表。"""
    ctx = getattr(page, "context", None)
    if ctx is None:
        raise PublishError("当前页无 browser context，无法导出 Cookie")
    try:
        raw = ctx.cookies()
    except Exception as exc:  # noqa: BLE001
        raise PublishError(f"读取页面 Cookie 失败：{exc}") from None
    if not isinstance(raw, list):
        raise PublishError("页面 Cookie 格式异常")
    return [c for c in raw if isinstance(c, dict)]


def export_session_from_page(
    page: Any,
    *,
    session_path: str | Path | None = None,
    domain: str | None = None,
    api_base: str | None = None,
) -> dict[str, Any]:
    """导出登录 Cookie 到 ``.tmall_session.json``。

    返回 ``{"ok": True, "path": "<绝对或相对路径字符串>"}``。
    缺登录 Cookie 时抛 ``PublishError``（任务应失败）。
    """
    raw = _cookies_from_page(page)
    filtered = filter_tmall_cookies(raw)
    dom = (domain or os.getenv("TMALL_DOMAIN") or "").strip() or DEFAULT_DOMAIN
    base = (
        (api_base or os.getenv("TMALL_API_BASE") or "").strip() or DEFAULT_API_BASE
    )
    try:
        payload = cookies_to_session_payload(
            filtered, domain=dom, api_base=base.rstrip("/")
        )
    except SessionImportError as exc:
        raise PublishError(f"导出天猫 Session 失败：{exc}") from None
    # 排障：确认发布域票是否进了 Session（缺 .tmall.com 时 HTTP 上架必挂）。
    domains = sorted(
        {
            str(c.get("domain") or "")
            for c in (payload.get("cookies") or [])
            if isinstance(c, dict)
        }
    )
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    write_session_payload(payload, path)
    return {
        "ok": True,
        "path": str(path),
        "cookie_n": len(payload.get("cookies") or []),
        "cookie_domains": domains,
    }
