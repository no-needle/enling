"""通过 CDP 从已运行的浏览器读取 Cookie。

职责
----
Playwright `connect_over_cdp` 附着调试端口，汇总各 context 的 cookies。
不关闭用户浏览器进程。

知识点
------
- 新版 Chrome 对**默认用户目录**常忽略 `--remote-debugging-port`，
  日常桌面 Chrome 的 9222 会 ECONNREFUSED；应用 Cookie 头导入，或非默认 user-data-dir。
- 依赖可选：`playwright`（未安装时给出明确提示）

标准库 / 第三方
--------------
- os / sys / pathlib：拼日常 Chrome 目录、平台判断
- playwright.sync_api：CDP
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from .cookies import BrowserSessionError


def default_chrome_user_data_dir() -> Path | None:
    """本机日常 Chrome 配置目录。"""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        if local:
            return Path(local) / "Google" / "Chrome" / "User Data"
        return None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    return Path.home() / ".config" / "google-chrome"


def format_cdp_setup_help(
    *, cookie_cli_hint: str = "python -m taskhub_browser import-cookie"
) -> str:
    """CDP 不可用时的操作说明。"""
    profile = default_chrome_user_data_dir()
    profile_s = str(profile) if profile else r"%LOCALAPPDATA%\Google\Chrome\User Data"
    return (
        "说明：新版 Chrome（如 157）对日常默认用户目录会忽略 --remote-debugging-port，\n"
        f"因此无法 CDP 附着桌面 Chrome（目录约 {profile_s}）。\n"
        "9222 拒绝连接是预期现象，不是脚本配错。\n\n"
        "请改用 Cookie 头导入：\n"
        "1) 浏览器打开目标站并保持登录\n"
        "2) F12 → Network → 复制 Request Headers 的 Cookie 整段\n"
        f"3) {cookie_cli_hint} --cookie \"...\" --domain-filter <域名片段>\n\n"
        "若坚持 CDP：必须用非默认 --user-data-dir 启动并带 --remote-debugging-port=9222。"
    )


def fetch_cookies_via_cdp(cdp_url: str) -> list[dict[str, Any]]:
    """附着 CDP，返回所有 context 的 cookie dict 列表。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("缺少 playwright。请执行: pip install playwright") from exc

    url = (cdp_url or "").strip()
    if not url:
        raise BrowserSessionError(
            "未设置 CDP 地址（如 http://127.0.0.1:9222）。\n" + format_cdp_setup_help()
        )

    with sync_playwright() as p:
        try:
            browser = p.chromium.connect_over_cdp(url)
        except Exception as exc:
            raise BrowserSessionError(
                f"无法连接 CDP {url!r}。\n{format_cdp_setup_help()}\n原始错误: {exc}"
            ) from exc
        try:
            contexts = list(browser.contexts)
            if not contexts:
                raise BrowserSessionError(
                    "CDP 浏览器没有可用 context。请先在该浏览器打开并登录目标站点。"
                )
            collected: list[dict[str, Any]] = []
            for ctx in contexts:
                for c in ctx.cookies():
                    collected.append(dict(c))
            return collected
        finally:
            browser.close()
