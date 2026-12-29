"""支持 ``python -m taskhub_browser``。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .cdp import format_cdp_setup_help
from .cookies import BrowserSessionError
from .session import import_from_cdp, import_from_cookie_header


def _mask(token: str | None) -> str:
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"


def main(argv: list[str] | None = None) -> int:
    from taskhub_core.envload import load_envs

    load_envs()
    parser = argparse.ArgumentParser(
        prog="python -m taskhub_browser",
        description="浏览器登录态工具（Cookie / CDP → session.json）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    ic = sub.add_parser("import-cookie", help="从 DevTools Cookie 头导入（推荐）")
    ic.add_argument("--cookie", required=True, help="Cookie 头内容")
    ic.add_argument(
        "--domain-filter",
        required=True,
        help="保留 domain 含该片段的 cookie，如 ecbis.cn",
    )
    ic.add_argument("--token-cookie", default="BI-token", help="作为 token 的 cookie 名")
    ic.add_argument(
        "--require",
        action="append",
        default=None,
        help="必需 cookie 名，可重复；默认至少要求 token-cookie",
    )
    ic.add_argument("--out", required=True, help="写出 session JSON 路径")

    ib = sub.add_parser("import-browser", help="CDP 导入（需非默认 user-data-dir）")
    ib.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 BROWSER_CDP 或 BIANJIE_CHROME_CDP",
    )
    ib.add_argument("--domain-filter", required=True)
    ib.add_argument("--token-cookie", default="BI-token")
    ib.add_argument("--require", action="append", default=None)
    ib.add_argument("--out", required=True)

    args = parser.parse_args(argv)
    requires = list(args.require or [])
    if args.token_cookie and args.token_cookie not in requires:
        # token 已由 token_cookie_name 校验；额外 require 由调用方指定
        pass

    try:
        if args.command == "import-cookie":
            path, payload = import_from_cookie_header(
                args.cookie,
                out=args.out,
                domain_filter=args.domain_filter,
                token_cookie_name=args.token_cookie or None,
                required_cookie_names=requires or None,
            )
        else:
            cdp = (
                (args.cdp or "").strip()
                or os.getenv("BROWSER_CDP", "").strip()
                or os.getenv("BIANJIE_CHROME_CDP", "").strip()
            )
            if not cdp:
                print(format_cdp_setup_help(), file=sys.stderr)
                return 1
            path, payload = import_from_cdp(
                cdp,
                out=args.out,
                domain_filter=args.domain_filter,
                token_cookie_name=args.token_cookie or None,
                required_cookie_names=requires or None,
            )
    except BrowserSessionError as exc:
        print(f"browser session failed: {exc}", file=sys.stderr)
        return 1
    except RuntimeError as exc:
        print(f"browser session failed: {exc}", file=sys.stderr)
        return 1

    n = len(payload.get("cookies") or [])
    print(f"imported {n} cookies → {Path(path)}; token={_mask(payload.get('token'))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
