# -*- coding: utf-8 -*-
"""apps 统一入口：一个 JSON 入参，一键跑任务。

推荐（唯一入参）
--------------
::

    python -m apps apps/jobs/doudian_publish.local.json

其它::

    python -m apps list
    python -m apps run apps/jobs/xxx.local.json
    python -m apps run doudian_publish --payload "{...}"
"""

from __future__ import annotations

# argparse：list / run。
import argparse

# json：打印结果 / 旧式 payload。
import json

# sys：argv / 退出码。
import sys

# Path：判断首参是否为任务文件。
from pathlib import Path

# typing：payload。
from typing import Any

from common.envload import load_envs

from .jobfile import JobFileError, load_job_file
from .registry import (
    JobRegistryError,
    ensure_builtin_jobs_loaded,
    list_jobs,
    run_job,
)

_DEFAULT_ENV_PACKAGES: dict[str, tuple[str, ...]] = {
    "doudian_publish": ("doudian",),
    "pdd_publish": ("pdd",),
    "pdd_session_refresh": ("pdd",),
}


def _execute(job: str, payload: dict[str, Any], env_packages: list[str]) -> int:
    pkgs = env_packages or list(_DEFAULT_ENV_PACKAGES.get(job) or ())
    load_envs(*pkgs)
    try:
        result = run_job(job, payload)
    except JobRegistryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"job failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok", True) else 2


def _looks_like_job_file(token: str) -> bool:
    if token in ("list", "run", "help", "-h", "--help"):
        return False
    if token.startswith("-"):
        return False
    path = Path(token)
    return token.lower().endswith(".json") or path.is_file()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m apps",
        description="任务一键入口：一个 JSON，或 list / run",
    )
    sub = p.add_subparsers(dest="command")

    sub.add_parser("list", help="列出已注册 job 名")

    run_p = sub.add_parser("run", help="运行任务（JSON 文件或旧式参数）")
    run_p.add_argument("target", nargs="?", help="job.json 或注册名")
    run_p.add_argument("--payload", default=None, help="JSON 字符串（旧式）")
    run_p.add_argument("--record-id", default=None)
    run_p.add_argument("--cdp", default=None)
    run_p.add_argument("--shop", default=None)
    run_p.add_argument("--consumer", default=None)
    run_p.add_argument("--dry-run", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    load_envs()
    ensure_builtin_jobs_loaded()

    # 唯一入参：任务 JSON（优先于子命令解析，避免 argparse 把路径当 command）
    if len(raw) == 1 and _looks_like_job_file(raw[0]):
        try:
            spec = load_job_file(raw[0])
        except JobFileError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return _execute(spec["job"], spec["payload"], spec["env_packages"])

    parser = build_parser()
    if not raw:
        parser.print_help()
        return 0

    args = parser.parse_args(raw)

    if args.command == "list":
        for name in list_jobs():
            print(name)
        return 0

    if args.command == "run":
        target = args.target
        if target and Path(target).is_file():
            try:
                spec = load_job_file(target)
            except JobFileError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            return _execute(spec["job"], spec["payload"], spec["env_packages"])

        job = (target or "").strip()
        if not job:
            print("run 需要 job.json 或注册名", file=sys.stderr)
            return 2
        if args.payload:
            try:
                payload = json.loads(args.payload)
            except json.JSONDecodeError as exc:
                print(f"invalid --payload JSON: {exc}", file=sys.stderr)
                return 2
            if not isinstance(payload, dict):
                print("--payload 必须是 JSON 对象", file=sys.stderr)
                return 2
        else:
            payload = {
                "record_id": args.record_id,
                "mode": "once" if args.record_id else "loop",
                "cdp_url": args.cdp,
                "shop": args.shop,
                "consumer": args.consumer,
                "do_submit": not args.dry_run,
            }
        return _execute(job, payload, [])

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
