# -*- coding: utf-8 -*-
"""天猫 CLI：Session 导入 + 登录探活 + 发布页 URL 探测。

用法
----
    python -m tmall session import-cookie --cookie "cookie2=...; _tb_token_=..."
    python -m tmall session whoami
    python -m tmall probe publish
"""

from __future__ import annotations

# argparse：子命令。
import argparse

# json：打印探活摘要。
import json

# os：读 TMALL_SESSION_FILE。
import os

# sys：stderr / 退出码。
import sys

# Path：Session 路径。
from pathlib import Path

from .client import DEFAULT_SESSION_PATH, SessionExpiredError, TmallClient
from .session.import_cookies import (
    SessionImportError,
    format_cdp_setup_help,
    import_browser_session,
    import_cookie_header,
    import_cookies_any,
)

# 发布相关常见入口（启发式；以你浏览器实际 host/path 为准，可 --url 追加）。
_DEFAULT_PROBE_URLS = (
    "/",
    "https://sell.publish.tmall.com/tmall/ai/category.htm",
    (
        "https://sell.publish.tmall.com/router/asyncOpt.htm"
        "?optType=categorySelectChildren&fromSmart=true"
    ),
    "https://myseller.taobao.com/",
    "https://qn.taobao.com/",
)


def _session_path() -> Path:
    env = os.getenv("TMALL_SESSION_FILE", "").strip()
    return Path(env) if env else DEFAULT_SESSION_PATH


def _mask_token(token: str | None) -> str:
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"


def _print_session_import_ok(path: Path | str, payload: dict) -> None:
    n = len(payload.get("cookies") or [])
    print(
        f"imported {n} cookies → {path}; token={_mask_token(payload.get('token'))}"
    )
    print("可用 TmallClient().load_session() 复用；勿提交 Session 文件。")


def _load_client(session_file: Path) -> TmallClient:
    client = TmallClient()
    try:
        client.load_session(session_file)
    except (OSError, ValueError) as exc:
        raise SystemExit(
            f"load session failed: {exc}\n"
            "请先: python -m tmall session import-cookie --cookie '...'"
        ) from exc
    return client


def cmd_session_import_cookie(args: argparse.Namespace, session_file: Path) -> int:
    try:
        if getattr(args, "from_json", None):
            path, payload = import_cookies_any(
                args.from_json,
                session_path=session_file,
                domain=args.domain,
                api_base=args.api_base,
            )
        else:
            path, payload = import_cookie_header(
                args.cookie,
                session_path=session_file,
                domain=args.domain,
                api_base=args.api_base,
            )
    except SessionImportError as exc:
        print(f"import-cookie failed: {exc}", file=sys.stderr)
        return 1
    _print_session_import_ok(path, payload)
    return 0


def cmd_session_import_browser(args: argparse.Namespace, session_file: Path) -> int:
    try:
        path, payload = import_browser_session(
            cdp_url=args.cdp,
            session_path=session_file,
            domain=args.domain,
            api_base=args.api_base,
        )
    except SessionImportError as exc:
        print(f"import-browser failed: {exc}", file=sys.stderr)
        print(format_cdp_setup_help(), file=sys.stderr)
        return 1
    _print_session_import_ok(path, payload)
    return 0


def cmd_session_whoami(_args: argparse.Namespace, session_file: Path) -> int:
    client = _load_client(session_file)
    try:
        info = client.whoami()
    except SessionExpiredError as exc:
        print(f"whoami: 未登录或失效 — {exc}", file=sys.stderr)
        if exc.body:
            print(json.dumps(exc.body, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_probe_publish(args: argparse.Namespace, session_file: Path) -> int:
    client = _load_client(session_file)
    urls = list(_DEFAULT_PROBE_URLS)
    for extra in args.url or []:
        urls.append(extra)
    rows = client.probe_urls(urls)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    print(
        "\n请把发布页 Network 里类目/传图/保存相关请求记到 tmall/docs/PUBLISH_PROBE.md",
        file=sys.stderr,
    )
    return 0


def _cmd_login(args, _session_file):
    """复用浏览器登录入口；步骤日志打 stderr，结束打印成功或失败。"""
    import logging

    from taskhub_core.runlog import get_logger

    from .browser import BrowserLoginError, ensure_login
    from .browser.runtime import launch_tmall_page

    # 点测：根 logger 打到 stderr，子模块 propagate 即可看到步骤。
    root = logging.getLogger()
    if not any(isinstance(h, logging.StreamHandler) for h in root.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        root.addHandler(handler)
    root.setLevel(logging.INFO)
    get_logger("tmall.cli.login")

    phone = (getattr(args, "phone", None) or "").strip()
    account = (getattr(args, "account", None) or "").strip()
    password = getattr(args, "password", None) or ""
    if not str(password).strip() and not phone:
        print("请提供 --password（配合 --account）或 --phone", file=sys.stderr)
        return 1
    if str(password).strip() and not account:
        print("密码登录需要 --account", file=sys.stderr)
        return 1

    keep_open = not bool(getattr(args, "close_tab", False))
    try:
        if str(password).strip():
            print(f"步骤:开始千牛密码登录 account={account}", file=sys.stderr)
        else:
            print(
                f"步骤:开始千牛短信登录 phone=***{phone[-4:]}",
                file=sys.stderr,
            )
        # 点测默认保留标签，方便确认是否点到登录、是否已进工作台。
        with launch_tmall_page(cdp_url=args.cdp, keep_open=keep_open) as page:
            # 点测默认 3 分钟，避免静默空等到 ensure_login 的 600s。
            ensure_login(
                page,
                phone=phone or None,
                account_name=account or None,
                password=password or None,
                timeout_sec=float(args.timeout or 180),
            )
    except BrowserLoginError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print("已进入千牛工作台" + ("（标签已保留）" if keep_open else ""))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tmall", description="天猫/千牛 Session 探活")
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="密码或短信登录千牛工作台")
    login.add_argument("--phone", default="", help="短信登录手机号（无密码时必填）")
    login.add_argument("--account", default="", help="密码登录账号名（account_name）")
    login.add_argument("--password", default="", help="密码登录密码")
    login.add_argument("--cdp", help="自动化 Chrome CDP URL")
    login.add_argument(
        "--timeout",
        type=float,
        default=180,
        help="登录总超时秒数（默认 180）",
    )
    login.add_argument(
        "--close-tab",
        action="store_true",
        help="结束后关闭本次打开的标签（默认保留以便核对）",
    )
    login.set_defaults(func=_cmd_login)

    sess = sub.add_parser("session", help="Cookie / CDP Session")
    sess_sub = sess.add_subparsers(dest="session_command", required=True)

    p_imp = sess_sub.add_parser("import-cookie", help="从 Cookie 头或 JSON 导入")
    p_imp.add_argument("--cookie", default="", help="Cookie 请求头字符串")
    p_imp.add_argument(
        "--from-json",
        default=None,
        help="影刀/浏览器 cookies JSON 文件路径",
    )
    p_imp.add_argument(
        "--domain",
        default=None,
        help="覆盖默认 sell.publish.tmall.com",
    )
    p_imp.add_argument(
        "--api-base",
        default=None,
        help="覆盖默认 https://sell.publish.tmall.com",
    )
    p_imp.set_defaults(func=cmd_session_import_cookie)

    p_br = sess_sub.add_parser("import-browser", help="CDP 附着导出 Cookie")
    p_br.add_argument("--cdp", default=None, help="CDP URL，默认读 TMALL_CHROME_CDP")
    p_br.add_argument("--domain", default=None)
    p_br.add_argument("--api-base", default=None)
    p_br.set_defaults(func=cmd_session_import_browser)

    p_who = sess_sub.add_parser("whoami", help="探活是否仍登录")
    p_who.set_defaults(func=cmd_session_whoami)

    probe = sub.add_parser("probe", help="接口探活")
    probe_sub = probe.add_subparsers(dest="probe_command", required=True)
    p_pub = probe_sub.add_parser("publish", help="探测卖家中心/发布相关 URL")
    p_pub.add_argument(
        "--url",
        action="append",
        default=[],
        help="追加探测 URL，可重复",
    )
    p_pub.set_defaults(func=cmd_probe_publish)

    return parser


def main(argv: list[str] | None = None) -> int:
    from taskhub_core.envload import load_envs

    load_envs("tmall")
    parser = build_parser()
    args = parser.parse_args(argv)
    session_file = _session_path()
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 2
    return int(func(args, session_file))
