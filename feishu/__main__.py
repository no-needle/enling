"""支持 `python -m feishu` 做多维表自检（备用，不绑边界 BI 业务）。"""

from __future__ import annotations

import argparse
import json
import os
import sys

from dotenv import load_dotenv

from .auth import FeishuApiError
from .bitable import BitableClient


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="python -m feishu", description="飞书多维表公共工具")
    sub = parser.add_subparsers(dest="command", required=True)

    list_p = sub.add_parser("list-records", help="分页查询并打印记录（自检用）")
    list_p.add_argument("--app-token", required=True)
    list_p.add_argument("--table-id", required=True)
    list_p.add_argument("--filter", default=None, help="飞书筛选公式，可选")
    list_p.add_argument("--page-size", type=int, default=20)
    list_p.add_argument("--max-pages", type=int, default=1, help="自检默认只拉 1 页")

    args = parser.parse_args(argv)
    app_id = os.getenv("FEISHU_APP_ID", "").strip()
    app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        print("missing FEISHU_APP_ID / FEISHU_APP_SECRET", file=sys.stderr)
        return 1

    client = BitableClient(app_id=app_id, app_secret=app_secret)
    try:
        if args.command == "list-records":
            items = client.list_records(
                args.app_token,
                args.table_id,
                page_size=args.page_size,
                filter=args.filter,
                max_pages=args.max_pages,
            )
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
    except FeishuApiError as exc:
        print(f"feishu error code={exc.code} msg={exc.msg}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"feishu error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
