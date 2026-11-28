# -*- coding: utf-8 -*-
"""``python -m taskhub_server`` 启动 uvicorn。"""

from __future__ import annotations

# argparse：host/port。
import argparse

# os：默认环境。
import os

# uvicorn：ASGI 服务器。
import uvicorn


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m taskhub_server")
    p.add_argument(
        "--host",
        default=os.getenv("TASKHUB_HOST", "127.0.0.1"),
        help="监听地址",
    )
    p.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("TASKHUB_PORT", "8088")),
        help="端口（默认 8088）",
    )
    p.add_argument("--reload", action="store_true", help="开发热重载")
    args = p.parse_args(argv)
    uvicorn.run(
        "taskhub_server.app.main:app",
        host=args.host,
        port=args.port,
        reload=bool(args.reload),
    )


if __name__ == "__main__":
    main()
