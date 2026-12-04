# -*- coding: utf-8 -*-
"""任务：拼多多上架（纯接口版，从登录开始走完整闭环）。

与抖店任务的关系
----------------
``apps/doudian_publish.py`` 走「浏览器实体上架」；本任务全链路都是 HTTP：

    登录（会话探针 + 必要时浏览器登录）→ 取数（task_params / 飞书记录）
    → 图片直传 → create_new → save → submit → 线上校验 → 报告（→ 飞书回写）

入参（payload）
---------------
| 键 | 含义 |
|----|------|
| ``task_params`` | 完整商品参数（中文键，和飞书/影刀字段一致）；主路径 |
| ``record_id`` | 飞书多维表记录 ID（没给 task_params 时用它取数） |
| ``feishu_filter`` | 用公式筛一条待上架记录 |
| ``app_token`` / ``table_id`` | 飞书表定位（默认读 ``PDD_FEISHU_APP_TOKEN`` / ``PDD_FEISHU_TABLE_ID``）|
| ``do_submit`` | 是否正式提交（默认 True）；False 只存草稿 |
| ``verify`` | 是否做线上校验（默认 True）|
| ``update_feishu`` | 是否回写飞书（默认给了 record_id 就回写）|
| ``auto_login`` | Session 失效时是否自动开浏览器登录（默认 True）|
| ``cdp_url`` | CDP 地址（默认 ``CHROME_CDP`` → ``PDD_CHROME_CDP`` → 127.0.0.1:9222）|
| ``asset_dir`` | 本地图片根目录（相对路径按它解析）|
| ``report_path`` | 报告落盘位置（默认 ``pdd/.tmp/publish-<时间>.json``）|
| ``account`` | **多账号别名**（如 ``哇爱-旗舰店``）：决定用哪个店铺的 Session，并开启 Cookie 自动回写 |
| ``session_path`` | 直接指定 Session 文件（``account`` 优先；不填则用默认单账号路径）|

一次运行 = 一个商品（``mode=once``），与调度器「一条消息一个任务」一致。
"""

from __future__ import annotations

# argparse：独立 CLI。
import argparse

# functools：把 client 预绑定到 publish_from_task_params，队列循环里每单复用同一个
# 客户端（同一个 Cookie 罐），这样刷新出来的 Cookie 不会丢、也不会来回重连。
from functools import partial

# json：打印报告 / 读 task_params 文件。
import json

# sys：错误输出与退出码。
import sys

# Path：文件与报告路径。
from pathlib import Path

# time：默认报告文件名带时间戳。
import time

# typing：payload 标注。
from typing import Any

from common.defaults import resolve_cdp_url
from common.envload import load_envs
from common.runlog import ensure_run_log, get_logger

from pdd.client import PddClient
from pdd.login import PddLoginError, ensure_login
from pdd.publish.feishu import PddFeishuError, load_task_params, write_publish_result
from pdd.publish.pipeline import PublishError, PublishOptions, publish_from_task_params

from .registry import register

JOB_NAME = "pdd_publish"

# 默认报告目录：与 pdd/.tmp 一致（已 gitignore），批量跑时不污染仓库根
DEFAULT_REPORT_DIR = Path("pdd/.tmp")


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """任务入口：一条 payload 发一个商品，返回带报告的结果。"""
    ensure_run_log(JOB_NAME)
    log = get_logger(JOB_NAME)

    data = dict(payload or {})
    # 飞书准备应用统一输出单数 task_param，兼容原有拼多多任务文件。
    task_params = data.get("task_param") or data.get("task_params")
    record_id = str(data.get("record_id") or "").strip()
    feishu_filter = str(data.get("feishu_filter") or "").strip()
    do_submit = bool(data.get("do_submit", True))
    do_verify = bool(data.get("verify", True))
    auto_login = bool(data.get("auto_login", True))
    cdp_url = resolve_cdp_url(data.get("cdp_url") or data.get("cdp"))
    asset_dir = data.get("asset_dir")
    session_path = data.get("session_path")
    # 多账号：payload 里给 account 就走 pdd/.pdd_sessions/<别名>.json，
    # 并且本次运行里刷新的 Cookie 会实时回写该文件（PddClient 的内置能力）。
    account = str(data.get("account") or data.get("session_account") or "").strip() or None
    if account and not session_path:
        from pdd.session.store import AccountStore

        session_path = str(AccountStore().path_for(account))
    app_token = data.get("app_token")
    table_id = data.get("table_id")
    update_feishu = data.get("update_feishu")

    log.info(
        "步骤:解析入参 do_submit=%s verify=%s record_id=%s has_task_params=%s cdp=%s account=%s",
        do_submit,
        do_verify,
        record_id or "-",
        isinstance(task_params, dict) and bool(task_params),
        cdp_url,
        account or "-",
    )

    # 统一的拼多多客户端：整个 payload 内共用一个 Cookie 罐，
    # 任何一次响应里的 Set-Cookie 都会实时落盘到 account 对应的文件。
    pdd_client = PddClient(account=account, session_path=session_path)

    # ⓪ 队列模式：与抖店一致——没给 task_params / record_id 就按 loop 消费任务网关
    mode = str(data.get("mode") or "").strip() or (
        "once" if (isinstance(task_params, dict) and task_params) or record_id else "loop"
    )

    # ⓪-多账号：payload.accounts = [{alias, shop, channel, consumer}, ...]
    # 一个进程并发跑两个店铺的队列（队列按 channel+shop 隔离，互不抢单）。
    multi_accounts = data.get("accounts")
    if isinstance(multi_accounts, list) and multi_accounts:
        from pdd.queue import run_multi_account_loop

        if auto_login:
            # 只做本地 Session 检查：并发模式下不在这里开浏览器（会互相抢用户目录）
            from pdd.session.store import AccountStore

            store = AccountStore()
            for cfg in multi_accounts:
                alias = str((cfg or {}).get("alias") or "")
                if alias and not store.exists(alias):
                    log.warning("步骤:账号无 Session alias=%s（该线程会失败）", alias)
        result = run_multi_account_loop(
            multi_accounts,
            wait_seconds=float(data.get("wait_seconds") or data.get("wait") or 5),
            max_tasks=int(data.get("max_tasks") or 0),
            exit_when_empty=str(data.get("exit_when_empty", False)).strip().lower()
            in {"1", "true", "yes", "on"},
            do_submit=do_submit,
            update_feishu=True if update_feishu is None else bool(update_feishu),
            asset_dir=asset_dir,
        )
        log.info("步骤:多账号队列结束 ok=%s 账号数=%s", result.get("ok"), len(result.get("accounts") or {}))
        return {
            "job": JOB_NAME,
            "mode": "multi-account",
            "ok": bool(result.get("ok")),
            "accounts": result.get("accounts"),
        }
    if mode == "loop":
        from pdd.queue import PddQueueError, run_queue_loop

        if auto_login:
            login_summary = ensure_login(
                session_path=session_path,
                cdp_url=cdp_url,
                phone=data.get("phone") or None,
            )
            log.info("步骤:队列前登录 mode=%s", login_summary.get("mode"))
        try:
            reports = run_queue_loop(
                channel=data.get("channel"),
                shop=data.get("shop"),
                consumer=data.get("consumer"),
                wait_seconds=float(data.get("wait_seconds") or data.get("wait") or 5),
                max_tasks=int(data.get("max_tasks") or 0),
                exit_when_empty=str(data.get("exit_when_empty", False)).strip().lower()
                in {"1", "true", "yes", "on"},
                do_submit=do_submit,
                update_feishu=True if update_feishu is None else bool(update_feishu),
                asset_dir=asset_dir,
                # 把同一份 client 绑进上架函数：整轮跑批共用一个 Cookie 罐。
                publish_fn=partial(publish_from_task_params, client=pdd_client),
            )
        except PddQueueError as exc:
            raise PublishError(str(exc)) from exc
        finally:
            # 队列模式可能连跑几百单，收尾时兜底落盘一次（防抖窗口内的待写内容）。
            pdd_client.flush()
        # 空队列（reports 为空）说明「这一轮没活干」，不是失败；只有真报错才算失败
        ok = all(r.get("ok") for r in reports)
        log.info("步骤:队列结束 count=%s ok=%s", len(reports), ok)
        return {
            "job": JOB_NAME,
            "mode": "loop",
            "ok": ok,
            "reports": reports,
            "count": len(reports),
            "login": login_summary if auto_login else {"mode": "skipped"},
            "cdp_url": cdp_url,
        }

    # ① 取数：task_params 优先；否则从飞书按 record_id / filter 取
    if not isinstance(task_params, dict) or not task_params:
        if not (record_id or feishu_filter):
            raise PublishError(
                "payload 需要 task_params，或 record_id / feishu_filter 之一（从飞书取数）"
            )
        rid, task_params = load_task_params(
            record_id or None,
            filter=feishu_filter or None,
            app_token=app_token,
            table_id=table_id,
        )
        record_id = rid
        log.info("步骤:飞书取数 record_id=%s 字段数=%s", rid, len(task_params))
    else:
        # task_params 里也可能带记录 id（影刀表里的「记录id」）
        record_id = record_id or str(task_params.get("记录id") or task_params.get("record_id") or "")

    # ② 登录：有 Session 就复用；失效且允许自动登录时开浏览器
    login_summary: dict[str, Any] = {"mode": "skipped"}
    if auto_login:
        login_summary = ensure_login(
            session_path=session_path,
            cdp_url=cdp_url,
            phone=data.get("phone") or None,
        )
        log.info(
            "步骤:登录 mode=%s session=%s",
            login_summary.get("mode"),
            login_summary.get("session"),
        )
    else:
        log.info("步骤:登录 跳过（auto_login=false，直接复用本地 Session）")

    # ③ 上架
    report_path = data.get("report_path") or (
        DEFAULT_REPORT_DIR / f"publish-{time.strftime('%Y%m%d-%H%M%S')}.json"
    )
    # 关键：把 Session 读进这个 client。
    # ``publish_from_task_params`` 只在「没传 client」时才自己 load_session，
    # 传了 client 就完全信任它——这一步漏掉的话，跑批会一路报「会话已过期」。
    try:
        pdd_client.load_session()
    except (OSError, ValueError, FileNotFoundError) as exc:
        log.warning("步骤:加载 Session 失败（后续请求大概率报会话过期）%s", exc)
    options = PublishOptions(
        do_submit=do_submit,
        verify=do_verify,
        asset_dir=Path(asset_dir) if asset_dir else None,
        report_path=Path(report_path),
        download_headers=data.get("download_headers") or {},
        # 克隆路径：payload 里给 clone_from 就走「克隆 → 局部更新 → 提交」
        # （真机已打通，能带上源商品的详情图/素材/短标题）
        clone_from=int(data.get("clone_from") or 0) or None,
        clone_commit_id=data.get("clone_commit_id") or None,
    )
    report = publish_from_task_params(task_params, options=options, client=pdd_client)
    # 收尾兜底：把本轮最后一次 Cookie 变化写盘（含防抖窗口内的待写内容）。
    pdd_client.flush()
    log.info(
        "步骤:上架结束 goods_id=%s submitted=%s verify=%s",
        report.get("goods_id"),
        report.get("submitted"),
        (report.get("verify") or {}).get("state", "-"),
    )

    # ④ 回写飞书（给了 record_id 且没显式关掉才做）
    feishu_result: dict[str, Any] | None = None
    should_write = update_feishu if update_feishu is not None else bool(record_id)
    if should_write and record_id:
        try:
            feishu_result = write_publish_result(
                record_id,
                report,
                app_token=app_token,
                table_id=table_id,
            )
            log.info("步骤:回写飞书 record_id=%s ok=%s", record_id, feishu_result.get("ok", True))
        except PddFeishuError as exc:
            # 回写失败不影响上架结论
            feishu_result = {"ok": False, "warning": str(exc)}
            log.warning("步骤:回写飞书失败 %s", exc)

    return {
        "job": JOB_NAME,
        "ok": bool(report.get("ok")),
        "report": report,
        "login": login_summary,
        "feishu": feishu_result,
        "goods_id": report.get("goods_id"),
        "cdp_url": cdp_url,
    }


# replace=True：``python -m apps.pdd_publish`` 会把本模块作为 ``__main__`` 再导入一次，
# 与 ``apps.registry`` 里的自动发现各注册一遍（两个不同的函数对象），不加这个开关会报
# 「任务已注册」。用 replace 让后注册的那份生效，两条入口都能跑。
register(JOB_NAME, run, replace=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m apps.pdd_publish",
        description="拼多多纯接口上架：登录 → 传图 → 建壳 → 保存 → 提交 → 校验",
    )
    p.add_argument("--task-params-file", default=None, help="含完整商品参数的 JSON 文件")
    p.add_argument("--record-id", default=None, help="飞书多维表 record_id")
    p.add_argument("--feishu-filter", default=None, help='飞书筛选公式，如 CurrentValue.[上架状态] = "待上架"')
    p.add_argument("--app-token", default=None)
    p.add_argument("--table-id", default=None)
    p.add_argument("--cdp", default=None, help="默认见 common.defaults / PDD_CHROME_CDP")
    p.add_argument("--session", default=None, help="自定义 Session 路径")
    p.add_argument(
        "-A", "--account", default=None, metavar="ALIAS",
        help="多账号别名（pdd/.pdd_sessions/<别名>.json），Cookie 会实时回写",
    )
    p.add_argument("--clone-from", type=int, default=None, dest="clone_from",
                   help="克隆路径：源商品 goods_id（在售商品；继承详情图/素材/短标题）")
    p.add_argument("--clone-commit-id", default=None, dest="clone_commit_id",
                   help="克隆路径：源商品 goods_commit_id（建议给）")
    p.add_argument("--asset-dir", default=None)
    p.add_argument("--report", default=None, help="报告落盘路径")
    p.add_argument("--dry-run", action="store_true", help="只保存草稿，不正式提交")
    p.add_argument("--skip-login", action="store_true", help="跳过登录（直接复用本地 Session）")
    p.add_argument("--no-verify", action="store_true", help="不做线上校验")
    p.add_argument("--no-feishu-update", action="store_true", help="不回写飞书")
    # —— 队列模式（与抖店一致）——
    p.add_argument("--loop", action="store_true", help="消费任务网关队列（不传 record/task_params 时默认）")
    p.add_argument("--channel", default=None, help="平台名，默认 PDD_PUBLISH_CHANNEL 或 拼多多")
    p.add_argument("--shop", default=None, help="店铺名，默认 PDD_PUBLISH_SHOP")
    p.add_argument("--consumer", default=None, help="消费者标识，默认 PDD_PUBLISH_CONSUMER 或 pdd-auto")
    p.add_argument("--wait", type=float, default=5, help="长轮询等待秒数")
    p.add_argument("--max-tasks", type=int, default=0, help="最多处理几单，0 不限")
    p.add_argument("--exit-when-empty", action="store_true", help="队列空就退出（默认持续轮询）")
    return p


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：走 ``run_job``，自动落盘运行日志（``logs/pdd_publish/``）。"""
    load_envs("pdd")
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
        "feishu_filter": args.feishu_filter,
        "app_token": args.app_token,
        "table_id": args.table_id,
        "cdp_url": args.cdp,
        "session_path": args.session,
        "account": args.account,
        "clone_from": args.clone_from,
        "clone_commit_id": args.clone_commit_id,
        "asset_dir": args.asset_dir,
        "report_path": args.report,
        "do_submit": not args.dry_run,
        "verify": not args.no_verify,
        "auto_login": not args.skip_login,
        "channel": args.channel,
        "shop": args.shop,
        "consumer": args.consumer,
        "wait_seconds": args.wait,
        "max_tasks": args.max_tasks,
        "exit_when_empty": bool(args.exit_when_empty),
    }
    if args.loop:
        payload["mode"] = "loop"
    if args.no_feishu_update:
        payload["update_feishu"] = False

    from common.runlog import current_log_path

    try:
        result = run_job(JOB_NAME, payload)
    except (PublishError, PddLoginError, PddFeishuError) as exc:
        print(f"{JOB_NAME} failed: {exc}", file=sys.stderr)
        if current_log_path():
            print(f"log_file={current_log_path()}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 — CLI 边界统一转退出码
        print(f"{JOB_NAME} failed: {exc}", file=sys.stderr)
        if current_log_path():
            print(f"log_file={current_log_path()}", file=sys.stderr)
        return 1

    if current_log_path():
        print(f"log_file={current_log_path()}", file=sys.stderr)
    print(json.dumps(result.get("report") or result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
