# -*- coding: utf-8 -*-
"""拼多多上架队列：从任务网关取任务 → 查飞书 → 上架 → 回写 → ack。

和抖店完全同一套
----------------
队列能力直接复用 ``common.taskhub``（``TaskHubClient``：``take_task`` / ``ack_task`` /
``set_status`` / ``requeue``），流程顺序也照 ``doudian/publish/auto.py::run_auto_publish_loop``：

    取任务 → record_id → 飞书取数（复用抖店 loader）→ 上架 → 飞书回写 → ack

差别只有两个：
1. 平台名（``channel``）默认 ``拼多多``，环境变量用 ``PDD_PUBLISH_*``；
2. 上架走纯接口 ``pdd.publish.pipeline``，不开浏览器（登录另外一次性完成）。

知识点
------
- **长轮询**：``take_task(wait_seconds=…)`` 会在服务端挂到有任务或超时；返回 ``None``
  表示这轮空队列，不是错误。
- **ack 语义**：处理完必须 ack（``ok=True`` 完成 / ``ok=False`` 回异常），否则任务会
  一直停在「执行中」，下次别人取不到。缺 ``record_id`` 这种「脏任务」也要 ack 掉。
- **单笔失败不退出**：循环体整个包 try，失败记报告 + ack 失败，继续下一条。

标准库 / 第三方
--------------
- ``logging``：步骤日志（走 ``common.runlog``）
- ``typing``：标注
- ``common.taskhub``：队列网关客户端（``requests`` 封装）
"""

from __future__ import annotations

# logging：与其它业务包一致的步骤日志。
import logging

# threading：多账号并发消费——每个店铺一个线程，各自独立的 Cookie 罐与网关连接。
#           （为什么用线程而不是进程：纯 HTTP 客户端是 IO 密集，线程足够且共享日志/
#            配置方便；进程间再同步账号状态反而更麻烦。）
import threading

# typing：任务/报告标注。
from typing import Any, Callable

from common.taskhub import TaskHubClient, TaskHubError
from common.taskhub.lease import LeaseKeeper, renew_interval_seconds

__all__ = [
    "PddQueueError",
    "resolve_channel",
    "resolve_shop",
    "resolve_consumer",
    "list_tasks",
    "take_task",
    "ack_task",
    "run_queue_loop",
    "run_multi_account_loop",
]

logger = logging.getLogger("pdd.queue")


class PddQueueError(Exception):
    """队列消费失败（缺店铺配置 / 网关不可用）。"""


def resolve_channel(channel: str | None = None) -> str:
    """平台名：参数 → ``PDD_PUBLISH_CHANNEL`` → 默认 ``拼多多``。"""
    import os

    return (channel or os.getenv("PDD_PUBLISH_CHANNEL") or "拼多多").strip() or "拼多多"


def resolve_shop(shop: str | None = None) -> str:
    """店铺名：参数 → ``PDD_PUBLISH_SHOP``；缺了直接报错（队列按店铺隔离）。"""
    import os

    value = (shop or os.getenv("PDD_PUBLISH_SHOP") or "").strip()
    if not value:
        raise PddQueueError(
            "缺少店铺名：请传 payload.shop，或在 pdd/.env 配 PDD_PUBLISH_SHOP"
        )
    return value


def resolve_consumer(consumer: str | None = None) -> str:
    """消费者标识：参数 → ``PDD_PUBLISH_CONSUMER`` → ``pdd-auto``。"""
    import os

    return (consumer or os.getenv("PDD_PUBLISH_CONSUMER") or "pdd-auto").strip() or "pdd-auto"


def list_tasks(
    channel: str | None = None,
    shop: str | None = None,
    *,
    status: str | None = None,
    limit: int = 200,
    client: TaskHubClient | None = None,
) -> list[dict[str, Any]]:
    """只读查看队列（不取走任务）。"""
    hub = client or TaskHubClient()
    try:
        return hub.list_statuses(
            resolve_channel(channel), resolve_shop(shop), status=status, limit=limit
        )
    except TaskHubError as exc:
        raise PddQueueError(f"查看队列失败: {exc}") from exc


def take_task(
    channel: str | None = None,
    shop: str | None = None,
    consumer: str | None = None,
    *,
    wait_seconds: float = 20,
    client: TaskHubClient | None = None,
) -> dict[str, Any] | None:
    """取一条任务；空队列返回 ``None``。"""
    hub = client or TaskHubClient()
    try:
        return hub.take_task(
            resolve_channel(channel),
            resolve_shop(shop),
            resolve_consumer(consumer),
            wait_seconds=wait_seconds,
        )
    except TaskHubError as exc:
        raise PddQueueError(f"取任务失败: {exc}") from exc


def ack_task(
    task: dict[str, Any] | str,
    *,
    ok: bool = True,
    error: str = "",
    client: TaskHubClient | None = None,
) -> dict[str, Any] | None:
    """确认任务完成 / 回异常（不 ack 任务会卡在「执行中」）。"""
    hub = client or TaskHubClient()
    try:
        return hub.ack_task(task, ok=bool(ok), error=error or "")
    except TaskHubError as exc:
        logger.warning("步骤:ack失败（继续）: %s", exc)
        return None


def run_queue_loop(
    *,
    channel: str | None = None,
    shop: str | None = None,
    consumer: str | None = None,
    wait_seconds: float = 5,
    max_tasks: int = 0,
    exit_when_empty: bool = False,
    do_submit: bool = True,
    update_feishu: bool = True,
    asset_dir: str | None = None,
    client: TaskHubClient | None = None,
    loader: Any | None = None,
    publish_fn: Callable[..., dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """循环「取任务 → 上架 → 回写 → ack」，返回每单报告列表。

    :param max_tasks: ``0`` 表示不限单数
    :param exit_when_empty: True 时队列空就结束；默认 False 持续轮询
    :param publish_fn: 注入点上架函数（单测用），默认走 pipeline
    """
    from .publish.feishu import load_task_params, write_publish_result
    from .publish.pipeline import PublishOptions, publish_from_task_params

    ch = resolve_channel(channel)
    sh = resolve_shop(shop)
    cons = resolve_consumer(consumer)
    if client is not None:
        hub = client
    else:
        try:
            hub = TaskHubClient()
        except TaskHubError as exc:
            # 缺 TASKHUB_BASE_URL / TASKHUB_TOKEN 时给出可操作的提示，而不是裸异常
            raise PddQueueError(
                f"队列网关未配置（根 .env 需要 TASKHUB_BASE_URL / TASKHUB_TOKEN）: {exc}"
            ) from exc
    publish = publish_fn or publish_from_task_params

    reports: list[dict[str, Any]] = []
    n = 0
    logger.info(
        "步骤:队列循环开始 channel=%s shop=%s consumer=%s wait=%ss exit_when_empty=%s",
        ch,
        sh,
        cons,
        wait_seconds,
        exit_when_empty,
    )

    while True:
        if max_tasks and n >= max_tasks:
            break

        task: dict[str, Any] | None = None
        try:
            try:
                task = hub.take_task(ch, sh, cons, wait_seconds=wait_seconds)
            except TaskHubError as exc:
                logger.warning("步骤:取任务失败，稍后继续: %s", exc)
                continue

            if not task:
                if exit_when_empty:
                    logger.info("步骤:队列空，结束 n=%s", n)
                    break
                logger.info("步骤:队列空，继续轮询 n=%s wait=%ss", n, wait_seconds)
                continue

            # 每次领取都占用本轮额度，坏任务不能绕过上限。
            n += 1
            record_id = str(task.get("record_id") or task.get("记录id") or "").strip()
            if not record_id:
                # 脏任务也要 ack，否则永远卡在「执行中」
                logger.warning(
                    "步骤:任务缺少 record_id，ack失败并跳过 task_id=%s",
                    task.get("task_id") or "-",
                )
                hub.ack_task(task, ok=False, error="缺少 record_id")
                reports.append({"ok": False, "error": "缺少 record_id", "task_id": task.get("task_id")})
                continue

            logger.info(
                "步骤:取到任务 n=%s task_id=%s link_no=%s record_id=%s",
                n,
                task.get("task_id") or "-",
                task.get("link_no") or "-",
                record_id,
            )

            def _renew_product(
                task_id: str = str(task.get("task_id") or ""),
                token: str = str(task.get("run_id") or ""),
            ) -> dict | None:
                if not task_id or not token:
                    return None
                try:
                    return hub.renew_product_lease(task_id, token)
                except TaskHubError as renew_exc:
                    logger.warning("步骤:商品续租失败 %s", renew_exc)
                    return {"_error": renew_exc}

            from .publish._lease import _guard_lease
            from common.taskhub.lease import decide_renew

            held_until = {"value": task.get("leased_until")}

            def check_lease():
                response = _renew_product()
                error = response.get("_error") if isinstance(response, dict) else None
                clean = None if error else response
                if isinstance(clean, dict) and clean.get("leased_until"):
                    held_until["value"] = clean["leased_until"]
                decision = decide_renew(clean, error, until=held_until["value"])
                if decision == "extend":
                    return
                if decision == "keep":
                    logger.warning("步骤:商品续租网络失败，租约未到期，继续核验")
                    return
                raise PddQueueError("商品任务已失去执行权，停止写入")

            with LeaseKeeper(_renew_product, interval_sec=renew_interval_seconds()), _guard_lease(check_lease):
                rid, task_params = load_task_params(
                    record_id, loader=loader, with_assets=True, asset_dir=asset_dir
                )
                logger.info("步骤:飞书取数完成 record_id=%s 字段=%s", rid, len(task_params))
                state = str(task_params.get("上架状态") or "").strip()
                goods_text = str(task_params.get("商品ID") or "").strip()
                has_goods = goods_text.isdigit() and int(goods_text) > 0
                hold_status = state in {"待核验", "审核中", "已下架"}
                if state == "已上架":
                    report = {
                        "ok": True,
                        "skipped": True,
                        "block": [],
                        "task_id": task.get("task_id"),
                        "record_id": rid,
                        "skip_reason": "商品已上架，本次跳过提交",
                    }
                elif hold_status and not has_goods:
                    report = {
                        "ok": False,
                        "skipped": True,
                        "reconciled": True,
                        "block": [f"飞书状态为{state}，没有商品ID，未重新提交"],
                        "task_id": task.get("task_id"),
                        "record_id": rid,
                        "error": f"飞书状态为{state}，没有商品ID，未重新提交",
                        "skip_reason": f"飞书状态为{state}，没有商品ID，未重新提交",
                    }
                else:
                    report = publish(
                        task_params,
                        options=PublishOptions(
                            do_submit=do_submit,
                            asset_dir=None,  # 图已由 load_task_params 下载到 图片目录
                        ),
                    )
                    report["task_id"] = task.get("task_id")
                    report["record_id"] = rid
                    if not report.get("ok") and not report.get("block"):
                        report["block"] = [str(report.get("error") or "上架流程未通过")]
                if update_feishu and (not report.get("skipped") or report.get("reconciled")):
                    result = write_publish_result(rid, report, loader=loader)
                    report["feishu"] = result
                    if result.get("ok") is False and (
                        report.get("submitted") or report.get("goods_id") or report.get("reconciled")
                    ):
                        report["ok"] = False
                        report.setdefault("block", []).append(
                            result.get("warning") or "飞书回写失败，请补写，勿直接重发"
                        )
                reports.append(report)
                hub.ack_task(
                    task,
                    ok=bool(report.get("ok")),
                    error=(
                        str(report.get("skip_reason") or "")
                        if report.get("skipped") and report.get("ok")
                        else ("" if report.get("ok") else str(report.get("error") or report.get("block") or "")[:200])
                    ),
                )
            logger.info(
                "步骤:任务完成 n=%s goods_id=%s ok=%s",
                n,
                report.get("goods_id"),
                report.get("ok"),
            )

        except Exception as exc:  # noqa: BLE001 — 单笔失败不退出循环
            logger.exception("步骤:任务失败 n=%s: %s", n, exc)
            reports.append({"ok": False, "error": f"{type(exc).__name__}: {exc}", "task_id": (task or {}).get("task_id")})
            if task:
                hub.ack_task(task, ok=False, error=str(exc)[:200])

    logger.info("步骤:队列循环结束 count=%s", len(reports))
    return reports


# ─────────────────────────────────────────── 多账号并发（一进程跑两个店）


def run_multi_account_loop(
    accounts: list[dict[str, Any]],
    *,
    wait_seconds: float = 5,
    max_tasks: int = 0,
    exit_when_empty: bool = False,
    do_submit: bool = True,
    update_feishu: bool = True,
    asset_dir: str | None = None,
    publish_fn_factory: Callable[[str], Callable[..., dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """一个进程里并发消费多个账号的队列。

    每个账号一个线程，配置项（``alias`` / ``shop`` / ``channel`` / ``consumer``）
    各自独立；队列本身按 ``channel+shop`` 隔离，所以两个线程不会抢同一批任务。

    :param accounts: ``[{"alias": "哇爱-旗舰店", "shop": "哇爱旗舰店", ...}, ...]``
        —— ``alias`` 必填（决定用哪份 Session）；``shop`` 缺省回落到
        ``PDD_PUBLISH_SHOP``。
    :param publish_fn_factory: 给每个账号造一个「已绑定该账号客户端」的上架函数；
        默认按 ``PddClient(account=alias)`` 构造。单测可注入假实现。
    :return: ``{"ok": bool, "accounts": {alias: {"ok": bool, "reports": [...], "error": str|None}}}``
    """
    from .client import PddClient

    if not accounts:
        raise PddQueueError("accounts 不能为空（至少要一个账号）")

    results: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    lock = threading.Lock()

    def _worker(cfg: dict[str, Any]) -> None:
        alias = str(cfg.get("alias") or "").strip()
        try:
            if publish_fn_factory is not None:
                publish_fn = publish_fn_factory(alias)
            else:
                from .publish.pipeline import publish_from_task_params

                client = PddClient(account=alias)
                try:
                    client.load_session()
                except (OSError, ValueError, FileNotFoundError) as exc:
                    raise PddQueueError(f"账号 {alias} 的 Session 读不出来: {exc}") from exc

                def publish_fn(task: dict[str, Any], *, options: Any = None, **_kw: Any) -> dict[str, Any]:
                    return publish_from_task_params(task, options=options, client=client)

            reports = run_queue_loop(
                channel=cfg.get("channel"),
                shop=cfg.get("shop"),
                consumer=cfg.get("consumer") or f"pdd-auto-{alias}",
                wait_seconds=wait_seconds,
                max_tasks=max_tasks,
                exit_when_empty=exit_when_empty,
                do_submit=do_submit,
                update_feishu=update_feishu,
                asset_dir=asset_dir,
                publish_fn=publish_fn,
            )
            with lock:
                results[alias] = {"ok": all(r.get("ok") for r in reports), "reports": reports}
            logger.info("步骤:账号队列结束 alias=%s count=%s", alias, len(reports))
        except Exception as exc:  # noqa: BLE001 — 一个账号炸了不能带走另一个
            with lock:
                errors[alias] = f"{type(exc).__name__}: {exc}"
                results[alias] = {"ok": False, "reports": [], "error": errors[alias]}
            logger.exception("步骤:账号队列失败 alias=%s: %s", alias, exc)

    # 启动任何线程之前先核验全量配置，避免后一个账号报错时前一个已经领单。
    threads: list[threading.Thread] = []
    aliases = set()
    for index, cfg in enumerate(accounts, start=1):
        if not isinstance(cfg, dict):
            raise PddQueueError(f"第 {index} 项账号配置必须为对象")
        alias = str(cfg.get("alias") or "").strip()
        if not alias or alias in aliases:
            raise PddQueueError(f"第 {index} 项账号 alias 缺失或重复")
        resolve_shop(cfg.get("shop"))
        aliases.add(alias)
        threads.append(threading.Thread(target=_worker, args=(cfg,), name=f"pdd-queue-{alias}", daemon=True))
    if publish_fn_factory is None:
        # Session 也要在起线程前看完。第二项读不到文件时，第一项还不能领单。
        from .session.store import AccountStore

        store = AccountStore()
        for index, cfg in enumerate(accounts, start=1):
            alias = str(cfg.get("alias") or "").strip()
            if not store.exists(alias):
                raise PddQueueError(f"第 {index} 项账号 {alias} 没有 Session，未启动队列")
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    ok = all(item.get("ok") for item in results.values()) and not errors
    return {"ok": ok, "accounts": results}

