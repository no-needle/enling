# -*- coding: utf-8 -*-
"""任务：抖店无影刀上架。

主入参：``task_params`` = 完整「当前商品」字典（与影刀全局变量同形）。
``cdp_url`` 可省略，走 ``common.defaults.resolve_cdp_url`` 全局默认。

两层职责
--------
- **调度层**（``python -m scheduler``）：按本机 ``DEVICE_ID`` 拉任意 job，再
  ``run_job``；设备常驻循环在这里。
- **本任务**：默认 ``mode=once``（单条 ``task_params`` / ``record_id``）。
  ``mode=loop`` 仅兼容旧「商品队列」自循环；多脚本/多平台请用 scheduler。

::

    run_job("doudian_publish", {
        "task_params": { ...当前商品... },
        "do_submit": false,
    })
"""

from __future__ import annotations

# argparse：独立 CLI。
import argparse

# json：打印 / 读 task_params 文件。
import json

# sys：退出码。
import sys

# Path：--task-params-file。
from pathlib import Path

# typing：payload。
from typing import Any

from common.defaults import resolve_cdp_url
from common.envload import load_envs
from common.runlog import ensure_run_log, get_logger

from doudian.publish.auto import (
    AutoPublishError,
    dump_reports,
    publish_from_task_params,
    publish_one_record,
    run_auto_publish_loop,
)

from .registry import register

JOB_NAME = "doudian_publish"


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """统一任务入口。

    payload
    -------
    - ``task_params``：完整商品/任务参数（推荐；once 模式主路径）
    - ``record_id``：兼容旧用法，从飞书拉单
    - ``channel_task``：从渠道队列导入的商品引用，执行时从飞书补齐参数
    - ``mode``：``once``（推荐）| ``loop``（仅兼容：业务内消费 channel/shop 商品队列；
      设备级常驻请用 ``python -m scheduler``）
    - ``cdp_url``：可选；默认 ``CHROME_CDP`` / ``DOUDIAN_CHROME_CDP`` / ``127.0.0.1:9222``
    - ``do_submit`` / ``asset_dir`` / ``update_feishu`` 等
    - ``ensure_login``：默认 True；上架前先开浏览器并等待登录
    - ``shop``：目标店铺（任务 ``shop`` / 商品 ``销售店铺``）；登录后按此切店
    - ``anti_risk``：防风控（间隔/阻塞/旁路）；也可用 ``doudian/.env`` 的 ``DOUDIAN_ANTI_RISK*``
    - ``freight_id`` / ``运费模版映射``：运费模板（也可用 ``DOUDIAN_FREIGHT_ID``）
    """
    ensure_run_log(JOB_NAME)
    log = get_logger(JOB_NAME)

    data = dict(payload or {})
    do_submit = bool(data.get("do_submit", True))
    enable_spec_code = bool(data.get("enable_spec_code", False))
    use_spec_db = bool(data.get("use_spec_db", False))
    update_feishu = bool(data.get("update_feishu", True))
    ensure_login = bool(data.get("ensure_login", True))
    cdp_url = resolve_cdp_url(data.get("cdp_url") or data.get("cdp"))
    asset_dir = data.get("asset_dir")
    shop = str(data.get("shop") or "").strip() or None
    anti_risk = data.get("anti_risk")
    # 任务级运费配置（与环境变量合并在 load_freight_config）
    freight_config: dict[str, Any] = {}
    if data.get("freight_id") not in (None, ""):
        freight_config["freight_id"] = data.get("freight_id")
    if isinstance(data.get("运费模版映射"), dict):
        freight_config["运费模版映射"] = data["运费模版映射"]
    elif isinstance(data.get("freight_name_map"), dict):
        freight_config["运费模版映射"] = data["freight_name_map"]

    task_params = data.get("task_params")
    if "channel_task" in data:
        # 复用原渠道任务的参数构建逻辑。飞书读取发生在 Worker 执行时。
        from doudian.publish.feishu.load import build_task_params_from_queue_task

        load_envs("doudian")
        task_params = build_task_params_from_queue_task(data["channel_task"])
    record_id = str(data.get("record_id") or "").strip()
    mode = (
        data.get("mode")
        or ("once" if task_params or record_id else "loop")
    )
    mode = str(mode).strip()
    log.info(
        "步骤:解析入参 mode=%s do_submit=%s cdp=%s record_id=%s has_task_params=%s",
        mode,
        do_submit,
        cdp_url,
        record_id or "-",
        isinstance(task_params, dict) and bool(task_params),
    )

    if mode == "once" or task_params or record_id:
        if isinstance(task_params, dict) and task_params:
            link_no = task_params.get("链接编号") or ""
            log.info("步骤:task_params上架 链接编号=%s", link_no or "-")
            # payload.shop 优先；否则 task_params 内销售店铺 / shop
            report = publish_from_task_params(
                task_params,
                cdp_url=cdp_url,
                asset_dir=asset_dir,
                do_submit=do_submit,
                enable_spec_code=enable_spec_code,
                use_spec_db=use_spec_db,
                update_feishu=update_feishu,
                ensure_login=ensure_login,
                shop=shop,
                anti_risk=anti_risk if isinstance(anti_risk, dict) else None,
                freight_config=freight_config or None,
            )
        elif record_id:
            log.info("步骤:record_id上架 record_id=%s", record_id)
            report = publish_one_record(
                record_id,
                cdp_url=cdp_url,
                asset_dir=asset_dir,
                do_submit=do_submit,
                enable_spec_code=enable_spec_code,
                use_spec_db=True,
                ensure_login=ensure_login,
                shop=shop,
            )
        else:
            raise AutoPublishError(
                "once 模式需要 payload.task_params（完整商品参数）"
                "或兼容字段 record_id"
            )
        ok = not bool(report.get("block"))
        log.info(
            "步骤:once结束 ok=%s block=%s 商品ID=%s",
            ok,
            len(report.get("block") or []),
            report.get("商品ID") or "-",
        )
        return {
            "job": JOB_NAME,
            "mode": "once",
            "ok": ok,
            "report": report,
            "cdp_url": cdp_url,
        }

    log.info(
        "步骤:队列循环 channel=%s shop=%s consumer=%s",
        data.get("channel") or "-",
        data.get("shop") or "-",
        data.get("consumer") or "-",
    )
    write_db = bool(data.get("write_db", True))
    # 默认队列空也继续轮询；显式 true/1 才空队列退出
    _ewe = data.get("exit_when_empty", False)
    exit_when_empty = str(_ewe).strip().lower() in {"1", "true", "yes", "on"}
    reports = run_auto_publish_loop(
        channel=data.get("channel"),
        shop=data.get("shop"),
        consumer=data.get("consumer"),
        cdp_url=cdp_url,
        asset_dir=asset_dir,
        wait_seconds=float(data.get("wait_seconds") or data.get("wait") or 5),
        max_tasks=int(data.get("max_tasks") or 0),
        do_submit=do_submit,
        enable_spec_code=enable_spec_code,
        ensure_login=ensure_login,
        write_db=write_db,
        exit_when_empty=exit_when_empty,
        anti_risk=anti_risk if isinstance(anti_risk, dict) else None,
        freight_config=freight_config or None,
    )
    log.info("步骤:队列循环结束 count=%s", len(reports))
    return {
        "job": JOB_NAME,
        "mode": "loop",
        "ok": not any(r.get("block") for r in reports),
        "reports": reports,
        "count": len(reports),
        "cdp_url": cdp_url,
    }


register(JOB_NAME, run)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m apps.doudian_publish",
        description="抖店上架：推荐 --task-params-file；cdp 可省略用默认",
    )
    p.add_argument(
        "--task-params-file",
        default=None,
        help="含完整「当前商品」的 JSON 文件（task_params）",
    )
    p.add_argument(
        "--record-id",
        default=None,
        help="兼容：飞书 record_id（无 task_params 时）",
    )
    p.add_argument("--cdp", default=None, help="可选；默认见 common.defaults")
    p.add_argument("--asset-dir", default=None)
    p.add_argument("--channel", default=None)
    p.add_argument("--shop", default=None)
    p.add_argument("--consumer", default=None)
    p.add_argument("--wait", type=float, default=5)
    p.add_argument("--max-tasks", type=int, default=0)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--enable-spec-code", action="store_true")
    p.add_argument("--no-feishu-update", action="store_true")
    p.add_argument(
        "--skip-login",
        action="store_true",
        help="跳过「开浏览器+等待登录」（已登录调试 Chrome 时用）",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：走 ``run_job``，自动落盘运行日志（``logs/doudian_publish/``）。"""
    load_envs("doudian")
    # 延迟 import，避免与 registry 发现循环
    from .registry import ensure_builtin_jobs_loaded, run_job

    ensure_builtin_jobs_loaded()
    args = build_parser().parse_args(argv)
    task_params = None
    if args.task_params_file:
        path = Path(args.task_params_file)
        task_params = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(task_params, dict):
            print("task-params-file 根节点须为对象", file=sys.stderr)
            return 2
    payload: dict[str, Any] = {
        "task_params": task_params,
        "record_id": args.record_id,
        "mode": "once" if (task_params or args.record_id) else "loop",
        "cdp_url": args.cdp,
        "asset_dir": args.asset_dir,
        "channel": args.channel,
        "shop": args.shop,
        "consumer": args.consumer,
        "wait_seconds": args.wait,
        "max_tasks": args.max_tasks,
        "do_submit": not args.dry_run,
        "enable_spec_code": bool(args.enable_spec_code),
        "update_feishu": not args.no_feishu_update,
        "ensure_login": not bool(args.skip_login),
    }
    from common.runlog import current_log_path

    try:
        result = run_job(JOB_NAME, payload)
    except AutoPublishError as exc:
        print(f"{JOB_NAME} failed: {exc}", file=sys.stderr)
        path = current_log_path()
        if path:
            print(f"log_file={path}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"{JOB_NAME} failed: {exc}", file=sys.stderr)
        path = current_log_path()
        if path:
            print(f"log_file={path}", file=sys.stderr)
        return 1

    log_file = result.get("log_file") or (
        str(current_log_path()) if current_log_path() else ""
    )
    if log_file:
        print(f"log_file={log_file}", file=sys.stderr)
    if "report" in result:
        print(json.dumps(result["report"], ensure_ascii=False, indent=2))
    else:
        print(dump_reports(result.get("reports") or []))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
