"""快手小店 CLI：Session 导入 + photo/list。

用法
----
    python -m kwaixiaodian session import-cookie --cookie "did=...; kshop.api_st=..."
    python -m kwaixiaodian session show
    python -m kwaixiaodian photo-list --page-num 1 --page-size 10
"""

from __future__ import annotations

# argparse：子命令。
import argparse

# json：photo-list 输出。
import json

# os：读 KWAIXIAODIAN_SESSION_FILE。
import os

# sys：stderr / 退出码。
import sys

# Path：Session / 输出路径。
from pathlib import Path

from .client import (
    DEFAULT_SESSION_PATH,
    KwaixiaodianClient,
    PhotoListError,
)
from .session.import_cookies import (
    SessionImportError,
    format_cdp_setup_help,
    import_browser_session,
    import_cookie_header,
)


def _session_path() -> Path:
    env = os.getenv("KWAIXIAODIAN_SESSION_FILE", "").strip()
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
    print("可用 KwaixiaodianClient().load_session() 复用；勿提交 Session 文件。")


def _load_client(session_file: Path) -> KwaixiaodianClient:
    client = KwaixiaodianClient()
    try:
        client.load_session(session_file)
    except (OSError, ValueError, FileNotFoundError) as exc:
        print(f"load session failed: {exc}", file=sys.stderr)
        print(
            "请先: python -m kwaixiaodian session import-cookie --cookie '...'",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    return client


def cmd_session_import_cookie(args: argparse.Namespace, session_file: Path) -> int:
    try:
        path, payload = import_cookie_header(
            args.cookie,
            session_path=session_file,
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
        )
    except SessionImportError as exc:
        print(f"import-browser failed: {exc}", file=sys.stderr)
        print(format_cdp_setup_help(), file=sys.stderr)
        return 1
    _print_session_import_ok(path, payload)
    return 0


def cmd_session_show(session_file: Path) -> int:
    if not session_file.is_file():
        print(f"session missing: {session_file}", file=sys.stderr)
        return 1
    client = KwaixiaodianClient()
    try:
        client.load_session(session_file)
    except (OSError, ValueError) as exc:
        print(f"load session failed: {exc}", file=sys.stderr)
        return 1
    n = len(list(client.session.cookies))
    print(
        f"session={session_file} cookies={n} "
        f"token={_mask_token(client.token)} domain={client.domain}"
    )
    return 0


def cmd_photo_list(args: argparse.Namespace, session_file: Path) -> int:
    client = _load_client(session_file)
    try:
        data = client.photo_list(
            page_num=args.page_num,
            page_size=args.page_size,
            current_start=args.current_start or None,
            current_end=args.current_end or None,
            compare_start=args.compare_start or None,
            compare_end=args.compare_end or None,
            collaborate_type=args.collaborate_type,
        )
    except PhotoListError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI 边界统一转退出码
        print(f"photo-list failed: {exc}", file=sys.stderr)
        return 1

    rows = (data.get("data") or {}).get("data") or []
    total = (data.get("data") or {}).get("total")
    summary = {
        "result": data.get("result"),
        "total": total,
        "page_count": len(rows) if isinstance(rows, list) else None,
    }
    if args.out:
        out = Path(args.out)
        out.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"wrote {out}")
    if args.full:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m kwaixiaodian",
        description="快手小店生意通客户端（Cookie Session + photo/list）",
    )
    parser.add_argument(
        "--session",
        default=None,
        help=f"Session 文件路径（默认 {_session_path()}）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    session_p = sub.add_parser("session", help="Session 导入 / 查看")
    session_sub = session_p.add_subparsers(dest="session_command", required=True)

    import_cookie_p = session_sub.add_parser(
        "import-cookie",
        help="从 DevTools Cookie 头导入（推荐）",
    )
    import_cookie_p.add_argument(
        "--cookie",
        required=True,
        help='Cookie 头，如 "did=...; kshop.api_st=..."',
    )

    import_browser_p = session_sub.add_parser(
        "import-browser",
        help="CDP 附着导入",
    )
    import_browser_p.add_argument(
        "--cdp",
        default=None,
        help="默认环境变量 KWAIXIAODIAN_CHROME_CDP",
    )

    session_sub.add_parser("show", help="查看本地 Session 摘要（脱敏）")

    photo_p = sub.add_parser("photo-list", help="拉取协作视频列表 photo/list")
    photo_p.add_argument("--page-num", type=int, default=1)
    photo_p.add_argument("--page-size", type=int, default=10)
    photo_p.add_argument("--current-start", default="", help="YYYY-MM-DD")
    photo_p.add_argument("--current-end", default="", help="YYYY-MM-DD")
    photo_p.add_argument("--compare-start", default="", help="YYYY-MM-DD")
    photo_p.add_argument("--compare-end", default="", help="YYYY-MM-DD")
    photo_p.add_argument("--collaborate-type", default="ALL")
    photo_p.add_argument(
        "--out",
        default="",
        help="完整响应写入路径（默认只打摘要）",
    )
    photo_p.add_argument(
        "--full",
        action="store_true",
        help="stdout 打印完整 JSON（数据量大慎用）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    from taskhub_core.envload import load_envs

    load_envs("kwaixiaodian")
    parser = build_parser()
    args = parser.parse_args(argv)
    session_file = Path(args.session) if args.session else _session_path()

    if args.command == "session":
        if args.session_command == "import-cookie":
            return cmd_session_import_cookie(args, session_file)
        if args.session_command == "import-browser":
            return cmd_session_import_browser(args, session_file)
        if args.session_command == "show":
            return cmd_session_show(session_file)
    if args.command == "photo-list":
        return cmd_photo_list(args, session_file)
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
