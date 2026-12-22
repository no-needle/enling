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
        "do_submit": true,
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
from common.taskhub.lease import ensure_lease

from doudian.publish import auto
from doudian.publish.auto import (
    AutoPublishError,
    _record_id_of,
    _defer_review,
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
    - ``confirm_deleted_product_id``：在商家后台确认原商品已删除后，填写原 ID 字符串。
      只用于原设备的单次正式上架，仍会复核原店铺、审核记录及买家页。
    - ``ensure_login``：默认 True；上架前先开浏览器并等待登录
    - ``shop_info``：任务携带的店铺资料，用于确认上架目标
    - ``shop``：没有 ``shop_info.name`` 时使用的目标店铺
    - ``anti_risk``：防风控（间隔/阻塞/旁路）；也可用 ``doudian/.env`` 的 ``DOUDIAN_ANTI_RISK*``
    - ``freight_id`` / ``运费模版映射``：运费模板（也可用 ``DOUDIAN_FREIGHT_ID``）
    """
    # 同一进程可能执行多个任务，退出时恢复原上下文，避免 CLI 或旧网关误走下游。
    single_product = any(payload.get(key) for key in ("record_id", "task_param", "task_params", "channel_task"))
    token = _defer_review.set(payload.get("_defer_doudian_review") is True and single_product and payload.get("mode") != "loop")
    try:
        return _run_publish(payload)
    finally:
        _defer_review.reset(token)


def _has_review_note(fields):
    # 老任务和新任务都可能只剩备注，跨设备复查时必须识别两种写法以免重发。
    remark = str(auto.get_text(fields.get("备注")) or "")
    return any(note in remark for note in (auto._REVIEW_NOTE, auto._PENDING_NOTE))


def _publish_single_product(product: dict[str, Any], *, confirmed_id: str | None, **options) -> dict[str, Any]:
    """人工确认只解除一张旧回执，普通重试继续走原有的防重复提交流程。"""
    record_id = _record_id_of(product)
    shop = auto.resolve_shop_name(options["shop"], product, env_fallback=False)
    if confirmed_id is None:
        # 失败任务可能换机重跑。飞书审核期间只写状态和备注，另一台设备不能把空 ID 当成未提交。
        # 仅对有异常或审核标记、且本机没有回执的快照补查，避免每个新商品多请求一次飞书。
        if (options["do_submit"] and options["update_feishu"] and record_id and shop
                and not product.get("_force_republish") and not auto.get_text(product.get("商品ID"))
                and (auto.get_text(product.get("上架状态")) in ("数据异常", "审核中")
                     or _has_review_note(product))):
            loader = auto.DoudianFeishuLoader()
            options["loader"] = loader
            if not auto._pending_receipt_path(loader, record_id, shop).is_file():
                fields = loader.get_product_record(record_id).get("fields") or {}
                if (not auto.get_text(fields.get("商品ID")) and
                        (auto.get_text(fields.get("上架状态")) == "审核中" or
                         _has_review_note(fields))):
                    raise AutoPublishError("飞书显示商品已提交，本机没有核验回执，请回到原设备复查，勿重复发布")
        return publish_from_task_params(product, **options)

    if (not record_id or not shop or auto.get_text(product.get("商品ID"))
            or auto.get_text(product.get("上架状态")) == "已上架"):
        raise AutoPublishError("确认删除仅用于有飞书记录、店铺且商品 ID 为空的原任务")
    loader = auto.DoudianFeishuLoader()
    receipt = auto._pending_receipt_path(loader, record_id, shop)
    if not auto._receipt_matches(receipt, confirmed_id):
        raise AutoPublishError("确认的商品 ID 与本机待核验回执不符或回执已处理，请核对原任务和设备")

    # 买家页失效也可能是正常审核。人工确认仍须核对原店、指定 ID、最新飞书及平台响应。
    # 复用同一个自动化浏览器，商家查询报错或查到在审、在售商品时都不能解除防重。
    browser = auto.DoudianPublishBrowser()
    try:
        browser.open()
        auto._verify_publish_shop(browser, shop, login=options["ensure_login"], login_phone=options["login_phone"])
        report = {"商品ID": confirmed_id, "block": []}
        progress = auto._review_once(browser.context, report, browser.page, {})
        if not progress or progress["missing"] != 1:
            state = report.get("商品核验") or "查询异常"
            raise AutoPublishError(f"原商品核验结果为{state}，未重新发布，请移除删除确认后复查原商品")
        fields = loader.get_product_record(record_id).get("fields") or {}
        if (auto.get_text(fields.get("商品ID")) or
                auto.get_text(fields.get("上架状态")) not in ("数据异常", "待上架", "审核驳回")):
            raise AutoPublishError("飞书已有商品或上架状态不允许重新发布，请核对原商品")
        ensure_lease()
        log = get_logger(JOB_NAME)
        if not auto._clear_pending_receipt(receipt, report, log):
            raise AutoPublishError("原商品回执已变化或无法清理，已停止重新发布")
        log.info("步骤:已人工确认原商品 %s 删除，按正常流程重新上架", confirmed_id)
        # 不设置强制发布。真正上架前仍按常规流程核对飞书和可能出现的新回执。
        return publish_from_task_params(product, browser=browser, loader=loader, **options)
    finally:
        browser.close()


def _run_publish(payload: dict[str, Any]) -> dict[str, Any]:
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
    confirmed_id = data.get("confirm_deleted_product_id")
    if confirmed_id is not None:
        # 商品编号可能超出 JavaScript 安全整数范围，必须由操作者显式输入完整字符串。
        if (not isinstance(confirmed_id, str) or not confirmed_id.isascii() or
                not confirmed_id.isdigit() or not confirmed_id.strip("0")):
            raise AutoPublishError("confirm_deleted_product_id 必须填写已确认删除的原商品 ID 字符串")
        if not do_submit or not update_feishu or force_republish or data.get("mode") == "loop":
            raise AutoPublishError("确认删除只支持单次正式上架并回写飞书，不能与强制发布同时使用")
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
        or ((force_republish or confirmed_id) and record_id and not task_params and not business.get("上架属性"))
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
    if confirmed_id and (not task_params or mode != "once" or
                         (record_id and _record_id_of(task_params) not in ("", record_id))):
        raise AutoPublishError("确认删除需要单次上架任务且飞书记录必须一致")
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
            # 只有下面明确放行的任务级开关可以触发重发，飞书数据和嵌套参数不能绕过回执检查。
            task_params = dict(task_params)
            task_params.pop("_force_republish", None)
            task_params.pop("confirm_deleted_product_id", None)
            # 手工下发的完整商品可能只在任务顶层带飞书记录 ID。补进副本，确保校验失败也能回写原行。
            if record_id and not _record_id_of(task_params):
                task_params = {**task_params, "记录id": record_id}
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
            report = _publish_single_product(
                task_params,
                confirmed_id=confirmed_id,
                cdp_url=cdp_url,
                asset_dir=asset_dir,
                do_submit=do_submit,
                enable_spec_code=enable_spec_code,
                use_spec_db=use_spec_db,
                update_feishu=update_feishu,
                write_db=bool(data.get("write_db", True)),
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
        # 单次任务已完成平台响应处理和结果回写，直接回报网关，避免空等占用设备。
        log.info(
            "步骤:once结束 ok=%s block=%s 商品ID=%s",
            ok,
            len(report.get("block") or []),
            report.get("商品ID") or "-",
        )
        pending = report.pop("pending_review", None)
        if pending:
            pending["shop"] = shop or pending["shop"]
        return {
            **({"pending_review": pending} if pending else {}),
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
