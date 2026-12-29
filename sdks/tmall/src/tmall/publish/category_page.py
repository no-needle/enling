# -*- coding: utf-8 -*-
"""天猫发布类目页导航（一期骨架：只打开页面，不做选类/提交）。

对齐 ``PUBLISH_PROBE``：默认进 AI 类目页；用 URL/host 判断是否掉登录。
"""

from __future__ import annotations

# os：读环境变量。常用 API：os.getenv("KEY") / os.getenv("KEY", 默认)。
# 本文件用 TMALL_CATEGORY_PAGE_URL 覆盖默认类目页，避免写死探活 URL。
import os

# typing：Playwright page 无稳定类型包时用 Any 标注。
from typing import Any

# urllib.parse：urlsplit 拆 host，判断是否落在 sell.publish.tmall.com。
from urllib.parse import urlsplit

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from taskhub_browser.rpa import rpa_action

DEFAULT_CATEGORY_PAGE_URL = (
    "https://sell.publish.tmall.com/tmall/ai/category.htm"
)

_PUBLISH_HOST_SUFFIX = "sell.publish.tmall.com"

_LOGIN_URL_HINTS = (
    "login.taobao.com",
    "login.tmall.com",
    "loginmyseller.taobao.com",
    "/login",
    "passport",
)


class PublishError(RuntimeError):
    """发布页导航或会话校验失败。"""


def resolve_category_page_url(url: str | None = None) -> str:
    """显式 url > 环境变量 > 默认类目页。"""
    raw = (url or os.getenv("TMALL_CATEGORY_PAGE_URL") or "").strip()
    return raw or DEFAULT_CATEGORY_PAGE_URL


def url_looks_like_login(url: str) -> bool:
    text = (url or "").lower()
    return any(h in text for h in _LOGIN_URL_HINTS)


def url_on_publish_host(url: str) -> bool:
    host = (urlsplit(url or "").hostname or "").lower()
    return host == _PUBLISH_HOST_SUFFIX or host.endswith("." + _PUBLISH_HOST_SUFFIX)


def open_category_page(page: Any, *, url: str | None = None) -> dict[str, Any]:
    """同窗打开类目页；掉登录或非发布域则抛 ``PublishError``。

    返回 ``{"ok": True, "url": <最终 url>}``。
    """
    target = resolve_category_page_url(url)
    try:
        rpa_action(page.goto, target, wait_until="load", timeout=30_000)
    except Exception as exc:  # noqa: BLE001 — Playwright Error 等
        raise PublishError(f"打开天猫类目页失败：{exc}") from None
    final = str(getattr(page, "url", "") or "")
    if url_looks_like_login(final):
        raise PublishError(
            "打开类目页后仍像登录页，请先完成千牛登录或检查 Session"
        )
    if not url_on_publish_host(final):
        raise PublishError(
            f"类目页未落在 sell.publish.tmall.com：{final[:160]}"
        )
    return {"ok": True, "url": final}
