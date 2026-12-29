# -*- coding: utf-8 -*-
"""``python -m scheduler`` 入口。"""

from __future__ import annotations

# argparse：wait / max-tasks 等。
import argparse

# sys：退出码。
import sys

from pathlib import Path  # 完整执行器只读取自己的设备配置。
from dotenv import load_dotenv  # 服务管理器注入的变量优先。

from .worker import run_worker


def main(argv: list[str] | None = None) -> int:
    load_dotenv(Path(__file__).resolve().with_name(".env"), override=False, interpolate=False)
    p = argparse.ArgumentParser(
        prog="python -m scheduler",
        description="按 DEVICE_ID 拉取调度任务并 run_job（多脚本/多平台）",
    )
    p.add_argument(
        "--device-id",
        default=None,
        help="覆盖环境变量 DEVICE_ID",
    )
    p.add_argument(
        "--wait",
        type=float,
        default=None,
        help="空队列长轮询秒数（默认 SCHEDULER_WAIT_SECONDS 或 20）",
    )
    p.add_argument(
        "--max-tasks",
        type=int,
        default=0,
        help="处理若干条后退出；0=不限制（常驻）",
    )
    p.add_argument(
        "--once-empty-exit",
        action="store_true",
        help="队列空则退出（默认空队列继续轮询）",
    )
    args = p.parse_args(argv)
    try:
        summary = run_worker(
            device_id=args.device_id,
            wait_seconds=args.wait,
            max_tasks=int(args.max_tasks or 0),
            exit_when_empty=bool(args.once_empty_exit),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    print(
        f"scheduler done device={summary.get('device_id')} "
        f"processed={summary.get('processed')} "
        f"ok={summary.get('ok_count')} fail={summary.get('fail_count')}"
    )
    # 计划内重启要向常驻管理器报告正常退出，早前任务失败仍保留在统计和任务日志里。
    if summary.get("restart_requested"):
        return 0
    return 0 if not summary.get("fail_count") else 1


if __name__ == "__main__":
    raise SystemExit(main())
