"""支持 ``python -m taskhub_feishu``：多维表自检 + 群 Webhook 探活。"""

from __future__ import annotations

# argparse：子命令。
import argparse

# json：打印响应。
import json

# os：读 FEISHU_APP_*。
import os

# sys：stderr / 退出码。
import sys

from taskhub_core.envload import load_envs

from .auth import FeishuApiError
from .bitable import BitableClient
from .webhook import FeishuWebhookClient, FeishuWebhookError


def main(argv: list[str] | None = None) -> int:
    load_envs()
    parser = argparse.ArgumentParser(
        prog="python -m taskhub_feishu",
        description="飞书公共工具：多维表 / 群 Webhook",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    list_p = sub.add_parser("list-records", help="分页查询并打印记录（自检用）")
    list_p.add_argument("--app-token", required=True)
    list_p.add_argument("--table-id", required=True)
    list_p.add_argument("--filter", default=None, help="飞书筛选公式，可选")
    list_p.add_argument("--page-size", type=int, default=20)
    list_p.add_argument("--max-pages", type=int, default=1, help="自检默认只拉 1 页")

    notify_p = sub.add_parser("notify", help="群自定义机器人 Webhook 发文本")
    notify_p.add_argument("--text", required=True, help="消息正文")
    notify_p.add_argument(
        "--channel",
        default=None,
        help="场景名 → FEISHU_WEBHOOK_<CHANNEL>；省略用 FEISHU_WEBHOOK_URL",
    )
    notify_p.add_argument(
        "--url",
        default=None,
        help="直接指定 Webhook URL（优先于环境变量）",
    )

    args = parser.parse_args(argv)

    try:
        if args.command == "list-records":
            app_id = os.getenv("FEISHU_APP_ID", "").strip()
            app_secret = os.getenv("FEISHU_APP_SECRET", "").strip()
            if not app_id or not app_secret:
                print("missing FEISHU_APP_ID / FEISHU_APP_SECRET", file=sys.stderr)
                return 1
            client = BitableClient(app_id=app_id, app_secret=app_secret)
            items = client.list_records(
                args.app_token,
                args.table_id,
                page_size=args.page_size,
                filter=args.filter,
                max_pages=args.max_pages,
            )
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0

        if args.command == "notify":
            hook = FeishuWebhookClient(url=args.url, channel=args.channel)
            out = hook.send_text(args.text)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
    except FeishuApiError as exc:
        print(f"feishu error code={exc.code} msg={exc.msg}", file=sys.stderr)
        return 1
    except FeishuWebhookError as exc:
        print(f"webhook error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"feishu error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
