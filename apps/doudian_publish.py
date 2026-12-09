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

# random 取随机等待时长，time.sleep 在回报前等待，等待期间设备心跳由 Scheduler 线程维持。
import random
import time

# os：读 DOUDIAN_POST_PUBLISH_WAIT_* 回报前等待。
import os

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


def _account_login_phone(account: dict[str, Any]) -> str:
    """短信登录手机号：phone > login_id > account_name。"""
    return str(
        account.get("phone")
        or account.get("login_id")
        or account.get("account_name")
        or ""
    ).strip()


def _task_login_phone(data: dict[str, Any], shop_info: dict[str, Any]) -> str | None:
    """按任务指定账号或实际 Worker 设备，选出本次短信登录手机号。"""
    requested = str(data.get("account_name") or data.get("子账号") or "").strip()
    accounts = [
        a for a in (shop_info.get("accounts") or []) if isinstance(a, dict)
    ]
    if not accounts:
        # 渠道任务的手机号由店铺库提供，缺失时不能使用本机默认登录号。
        if not requested and (data.get("source_task_id") or data.get("legacy_source_id") or data.get("channel_task")):
            raise AutoPublishError("渠道任务未收到抖店登录账号，请核对店铺关联后重新复制")
        return requested or None

    device = data.get("_worker_device_id")
    eligible = [
        account
        for account in accounts
        if account.get("enabled")
        and str(account.get("account_name") or "").strip()
        and (
            not account.get("login_device_ids")
            or device in account["login_device_ids"]
        )
    ]
    by_name = {
        str(a.get("account_name") or "").strip(): a for a in eligible
    }
    if requested:
        if requested not in by_name:
            raise AutoPublishError("任务指定的抖店账号未启用或未绑定本机")
        return _account_login_phone(by_name[requested]) or requested
    if len(eligible) != 1:
        raise AutoPublishError("无法确定本机可用的唯一抖店账号，请检查登录设备绑定或指定 account_name")
    return _account_login_phone(eligible[0])


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """统一任务入口。

    payload
    -------
    - ``task_params``：完整商品/任务参数（推荐；once 模式主路径）
    - ``task_param``：新队列业务对象，可包含完整商品参数或飞书商品引用
    - ``record_id``：兼容旧用法，从飞书拉单
    - ``channel_task``：从渠道队列导入的商品引用，执行时从飞书补齐参数
    - ``mode``：``once``（推荐）| ``loop``（仅兼容：业务内消费 channel/shop 商品队列；
      设备级常驻请用 ``python -m scheduler``）
    - ``cdp_url``：可选；默认 ``CHROME_CDP`` / ``DOUDIAN_CHROME_CDP`` / ``127.0.0.1:9222``
    - ``do_submit``：仅 payload **顶层**可选；默认 True 正式提交。勿写进
      ``task_param``（误带会剔除）。队列下游创建时不会自动带上该字段。
    - ``force_republish``：顶层可选；允许已上架商品再走流程，不改变提交开关。
    - ``ensure_login``：默认 True；上架前先开浏览器并等待登录
    - ``shop_info``：任务携带的店铺资料，用于确认上架目标
    - ``shop``：没有 ``shop_info.name`` 时使用的目标店铺
    - ``anti_risk``：防风控（间隔/阻塞/旁路）；也可用 ``doudian/.env`` 的 ``DOUDIAN_ANTI_RISK*``
    - ``freight_id`` / ``运费模版映射``：运费模板（也可用 ``DOUDIAN_FREIGHT_ID``）
    """
    ensure_run_log(JOB_NAME)
    log = get_logger(JOB_NAME)

    data = dict(payload or {})
    enable_spec_code = bool(data.get("enable_spec_code", False))
    use_spec_db = bool(data.get("use_spec_db", False))
    update_feishu = bool(data.get("update_feishu", True))
    ensure_login = bool(data.get("ensure_login", True))
    cdp_url = resolve_cdp_url(data.get("cdp_url") or data.get("cdp"))
    asset_dir = data.get("asset_dir")
    business = data.get("task_param")
    if "task_param" in data and not isinstance(business, dict):
        raise AutoPublishError("task_param 必须是 JSON 对象")
    # 拷贝后再剔运行开关：do_submit / force_republish 只认 payload 顶层，
    # 不应混进商品字段（task_param / task_params）。误带入时直接丢弃。
    business = dict(business or {})
    business.pop("do_submit", None)
    business.pop("force_republish", None)
    # 缺省正式提交；仅顶层显式 false 才试跑。force_republish 只放行已上架，不改提交。
    do_submit = bool(data.get("do_submit", True))
    force_republish = data.get("force_republish") is True
    shop_info = data.get("shop_info")
    shop_info = shop_info if isinstance(shop_info, dict) else {}
    task_shop = str(shop_info.get("name") or "").strip()
    task_channel = str(shop_info.get("channel") or data.get("channel") or "").strip()
    shop = task_shop or str(data.get("shop") or business.get("shop") or "").strip() or None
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
    if isinstance(task_params, dict):
        task_params = dict(task_params)
        task_params.pop("do_submit", None)
        task_params.pop("force_republish", None)
    record_id = str(data.get("record_id") or business.get("record_id") or "").strip()
    # 来源任务 ID 标识渠道副本。只有引用字段的业务对象也需要先从飞书加载完整商品。
    reference_keys = {"record_id", "link_no", "channel", "shop", "source_task_id"}
    queue_reference = (
        "channel_task" in data
        or bool(data.get("source_task_id") or data.get("legacy_source_id"))
        or bool(business and record_id and business.keys() <= reference_keys)
    )
    prepared = bool(data.get("prepared_upstream_task_id"))
    if prepared:
        # 上游已组装完整商品，新格式直接使用 task_param，旧格式可以回退。
        task_params = business or task_params
        if not isinstance(task_params, dict) or not task_params:
            raise AutoPublishError("已准备任务缺少可用的 task_param")
    if not prepared and (
        (queue_reference and ("channel_task" in data or not task_params))
        or (force_republish and record_id and not task_params and not business.get("上架属性"))
    ):
        # 复用原渠道任务的参数构建逻辑。飞书读取发生在 Worker 执行时。
        from doudian.publish.feishu.load import build_task_params_from_queue_task

        legacy = data.get("channel_task")
        source = dict(legacy) if isinstance(legacy, dict) else {}
        for key in ("record_id", "link_no", "channel", "shop"):
            value = data.get(key) or business.get(key)
            if value:
                source[key] = value
        if shop:
            source["shop"] = shop
        if task_channel:
            source["channel"] = task_channel
        source["task_id"] = data.get("source_task_id") or data.get("legacy_source_id") or source.get("task_id")
        load_envs("doudian")
        task_params = build_task_params_from_queue_task(source)
    elif not task_params and "task_param" in data:
        if not business and not record_id:
            raise AutoPublishError("task_param 缺少商品参数或飞书 record_id")
        task_params = business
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
        # 使用账号名进入原短信登录流程，跳过登录时只执行现有店铺核对。
        login_phone = _task_login_phone(data, shop_info) if ensure_login else None
        if isinstance(task_params, dict) and task_params:
            if force_republish and task_params.get("上架状态") == "已上架":
                # 仅调整本次运行传给上架入口的副本，飞书原始状态由现有提交回写流程维护。
                log.info("步骤:重复上架测试，继续执行已上架商品 do_submit=%s", do_submit)
                task_params = {**task_params, "上架状态": "待上架", "_force_republish": True}
            if task_shop:
                # 店铺与渠道由任务携带的目录资料决定，同步给后续上架和回写步骤。
                # 飞书商品中的店铺字段可能是旧值，不能覆盖任务指定的上架目标。
                task_params = {**task_params, "shop": task_shop, "销售店铺": task_shop}
                if task_channel:
                    task_params["销售渠道"] = task_channel
            link_no = task_params.get("链接编号") or ""
            log.info("步骤:task_params上架 链接编号=%s", link_no or "-")
            # 上架流程用任务解析出的目标店铺校验浏览器登录态。
            report = publish_from_task_params(
                task_params,
                cdp_url=cdp_url,
                asset_dir=asset_dir,
                do_submit=do_submit,
                enable_spec_code=enable_spec_code,
                use_spec_db=use_spec_db,
                update_feishu=update_feishu,
                ensure_login=ensure_login,
                login_phone=login_phone,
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
                login_phone=login_phone,
                shop=shop,
            )
        else:
            raise AutoPublishError(
                "once 模式需要 payload.task_params（完整商品参数）"
                "或兼容字段 record_id"
            )
        ok = not bool(report.get("block"))
        if ok and not do_submit and not report.get("skipped") and not report.get("商品ID"):
            # 试跑没有商品 ID，网关记为已跳过，避免和正式上架成功混在一起。
            report["dry_run"] = True
        if ok and do_submit and report.get("商品ID"):
            # 提交成功→回报完成：本单节奏的一部分；默认 40–60s，配合传图后等待使墙钟约 3 分钟。
            # 环境变量可覆盖：DOUDIAN_POST_PUBLISH_WAIT_MIN_SEC / MAX_SEC
            def _f(name: str, default: float) -> float:
                raw = (os.getenv(name) or "").strip()
                if not raw:
                    return default
                try:
                    return float(raw)
                except ValueError:
                    return default

            lo = max(0.0, _f("DOUDIAN_POST_PUBLISH_WAIT_MIN_SEC", 40.0))
            hi = max(0.0, _f("DOUDIAN_POST_PUBLISH_WAIT_MAX_SEC", 60.0))
            if hi < lo:
                lo, hi = hi, lo
            delay = random.uniform(lo, hi) if hi > lo else lo
            if delay > 0:
                log.info("步骤:商品已上架，等待 %.1f 秒后回报任务完成", delay)
                time.sleep(delay)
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
