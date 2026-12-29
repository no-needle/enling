# -*- coding: utf-8 -*-
"""设备调度 API：对齐 ``take_dispatch_task`` / ``ack_dispatch_task``。"""

from __future__ import annotations

# asyncio：把 MySQL 的阻塞查询移到线程，事件循环仍能转发 Redis 通知。
import asyncio

# time：deadline。
import time

# fastapi：
from fastapi import APIRouter, Depends, Query, Request, Response

# Pydantic 限制单批大小，避免过大的上报请求。
from pydantic import BaseModel, Field

from ..auth import require_token
# 复用设备更新密钥校验，让领单设备与安装回执绑定同一个编号。
from .plugins import identity
from ..events import get_event_hub, publish_task_event
from ..models import AckBody
from .. import catalog, managed_update, store, task_logs

router = APIRouter(tags=["dispatch"], dependencies=[Depends(require_token)])


def _db(request: Request):
    return request.app.state.db


@router.get("/dispatch/next")
async def dispatch_next(
    request: Request,
    device_id: str = Query(...),
    timeout: float = Query(20, ge=0, le=120),
):
    return await _next(request, device_id, timeout, False)


@router.get("/dispatch/plugins/next")
async def _plugin_next(request: Request, device: str = Depends(identity),
                       timeout: float = Query(20, ge=0, le=120)):
    """专用路径在旧网关会明确返回 404，避免旧服务忽略新参数而派发内置任务。"""
    return await _next(request, device, timeout, True)


async def _next(request, device_id, timeout, plugins_only):
    """按 device_id 取一条调度任务；空则长轮询，仍空 204。

    优先领取明确指定给本机的任务，再领取本机有资格执行的未指定任务。
    每组按任务优先级和入队顺序领取。租约保证同一任务只会被一个消费者占坑。
    """
    db = _db(request)
    hub = get_event_hub()
    deadline = time.monotonic() + float(timeout)

    def claim():
        with db.lock:
            if managed_update.paused(db.conn, device_id):
                return None, False
            task = store.take_dispatch_task(db.conn, device_id=device_id, plugins_only=plugins_only)
            # 只有支持接收回执、能创建审核任务的网关才通知 Worker 拆分。
            # 管理员关闭审核应用或另配了下游时，保留原任务内核验，避免覆盖已有任务关联。
            if task and task["job"] in store.REVIEW_PARENTS and not task["payload"].get("_downstream_config"):
                target = store.PUBLISH_FLOWS[task["job"]]["review"]
                review_app = store.get_app_by_job(db.conn, target)
                # 审核必须回到提交设备读取原会话与防重回执。只装上架包时沿用任务内核验，
                # 防止把审核交给本机永远领不到的节点。老设备未声明清单时保持原协议。
                device = catalog.get_device(db.conn, device_id) or {}
                installed = device.get("rpa_meta", {}).get("installed_jobs")
                can_review = installed is None or target in installed
                return task, bool(review_app and review_app["enabled"] and can_review)
            return task, False

    while True:
        generation = hub.queue_generation()
        if db.backend == "mysql":
            # MySQL 共用一条写连接。领单在事件循环内排队，避免几十个线程同时争抢
            # db.lock，拖慢心跳、续租和健康检查。每个应用实例独立持有一把异步锁。
            gate = getattr(request.app.state, "claim_gate", None)
            if gate is None:
                gate = request.app.state.claim_gate = asyncio.Lock()
            async with gate:
                if await request.is_disconnected() or (timeout and time.monotonic() >= deadline):
                    return Response(status_code=204)
                task, defer_review = await asyncio.to_thread(claim)
        else:
            task, defer_review = claim()
        if task:
            publish_task_event(kind="task_updated", task=task)
            # 信封 device_id：指定设备用路由键；任意设备填领取方便于 Worker 侧日志
            route_device = (task.get("device_id") or "").strip()
            payload = dict(task.get("payload") or {})
            has_downstream = bool(payload.pop("_downstream_config", None))
            # 只有网关解释编排配置。旧 Worker 仍可返回完整批次，不能通过回报指定下游应用。
            split = payload.pop("fanout", None)
            payload.pop("_publish_plan", None)
            payload.pop("_workflow_name", None)
            payload.pop("_split", None)
            payload.pop("_waiting", None)
            if task["job"] in store.COLLECTORS:
                # 分页要回到首页设备复用会话。只安装采集入口时，沿用单任务采完的兼容模式。
                page_job = store.COLLECTORS[task["job"]].get("page_job")
                with db.lock:
                    device = catalog.get_device(db.conn, device_id) or {}
                    jobs = device.get("rpa_meta", {}).get("installed_jobs")
                    page_app = store.get_app_by_job(db.conn, page_job) if page_job else None
                payload["_paginate"] = bool(page_app and page_app["enabled"] and not has_downstream
                                            and (jobs is None or page_job in jobs))
            if task["job"] in store.COLLECTION_JOBS:
                payload["shop_key"] = task["shop_key"]
                payload.pop("shop_info", None)
            if task["job"] in store.COLLECTORS or task["job"] in store.PAGE_JOBS:
                # 事件发布后才构建本次 HTTP 响应的凭据，避免密码进入任务表、历史输出或推送。
                payload["task_id"] = task["task_id"]
                with db.lock:
                    store._enrich_payload_shop_credentials(
                        db.conn, payload, shop_key=task["shop_key"], account_name=task["account_name"])
                info = payload.get("shop_info") or {}
                if info.get("channel") not in store.COLLECTION_JOBS[task["job"]]["channels"]:
                    payload.pop("shop_info", None)
                else:
                    info["accounts"] = [a for a in info["accounts"]
                                        if a["enabled"] and a["account_name"] == task["account_name"]
                                        and (not a["login_device_ids"] or device_id in a["login_device_ids"])]
            # 使用与确认和派生逻辑相同的节点集合，新增下游无需修改领单协议。
            report_result = bool(split or has_downstream or defer_review or
                                 task["job"] in store.SUCCESS_RULES or task["job"] in store.COLLECTION_JOBS or
                                 task["job"] in {store.QUERY_JOB, store.PREPARE_PRODUCT_JOB,
                                                 *store.REVIEW_PARENTS, *store.REVIEW_FLOWS})
            if payload.get("prepared_upstream_task_id") and payload.get("task_param"):
                # 已准备任务只交付完整业务参数，渠道引用由管理端保留。
                payload.pop("channel_task", None)
            return {
                # 新 Worker 连接旧网关时保持串行，只有支持并发互斥的网关才能开启并行。
                "parallel_dispatch": True,
                "task_id": task["task_id"],
                "run_id": task["run_id"],
                "job": task["job"],
                "device_id": route_device or device_id,
                "payload": payload,
                "env_packages": task.get("env_packages") or [],
                "status": task.get("status") or "执行中",
                "priority": int(task.get("priority") or 0),
                "consumer": task.get("consumer") or device_id,
                "leased_until": task.get("leased_until"),
                "has_downstream": has_downstream,
                "report_result": report_result,
                "defer_doudian_review": defer_review,
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return Response(status_code=204)
        # Redis 通知可能丢失，保留定期回查用于断线和外部导入。
        await hub.wait_for_queue_change(generation, min(remaining, 3.0 if db.backend == "mysql" else 0.4))


class LogEntry(BaseModel):
    seq: int = Field(ge=1)
    created_at: float
    content: str = Field(max_length=4096)


class LogBatch(BaseModel):
    entries: list[LogEntry] = Field(min_length=1, max_length=100)


@router.post("/dispatch/runs/{run_id}/logs")
def dispatch_append_logs(request: Request, run_id: str, body: LogBatch):
    """网关令牌与领取时签发的随机批次 ID 共同授权写入。"""
    db = _db(request)
    with db.lock:
        task_logs.append(db.conn, run_id, body.entries)
    # 已过期或随任务删除的批次也返回成功，以便设备丢弃积压。
    return {"ok": True}


@router.post("/dispatch/ack")
def dispatch_ack(request: Request, body: AckBody):
    """确认完成；终态重复 ack 幂等。"""
    db = _db(request)
    with db.lock:
        before = store.get_dispatch_by_id(db.conn, body.task_id)
        previous_child = (before or {}).get("payload", {}).get("downstream_task_id")
        row = store.ack_dispatch_task(
            db.conn, body.task_id, ok=body.ok, error=body.error,
            result=body.result, leased_until=body.leased_until, skipped=body.skipped,
            run_id=body.run_id,
        )
        child_id = (row or {}).get("payload", {}).get("downstream_task_id")
        # 重复确认或本轮失败时，已有下游仍可查询，但无需再次广播创建事件。
        child = store.get_dispatch_by_id(db.conn, child_id) if child_id and child_id != previous_child else None
        # 多下游独立唤醒，重复确认不重复广播。
        new_children = []
        if row and (row["job"] in store.COLLECTORS or row["job"] in store.SUCCESS_RULES or row["payload"].get("fanout")):
            old = before["payload"].get("downstream_task_ids") or {}
            for job, tid in (row["payload"].get("downstream_task_ids") or {}).items():
                if tid != old.get(job):
                    new_children.append(store.get_dispatch_by_id(db.conn, tid))
    if row:
        publish_task_event(kind="task_updated", task=row)
    if child:
        publish_task_event(kind="task_created", task=child)
    for created in new_children:
        publish_task_event(kind="task_created", task=created)
    return row or {"task_id": body.task_id, "ok": body.ok}


class RenewBody(BaseModel):
    task_id: str
    run_id: str


class _SplitDetail(RenewBody):
    """仅允许提交飞书明细引用，应用和设备由服务端解析。"""
    channel: str = Field(min_length=1)
    shop: str = Field(min_length=1)
    record_id: str = Field(pattern=r"^rec[a-zA-Z0-9]+$")
    link_no: str = Field(min_length=1)
    account_name: str = ""
    lookup_only: bool = False


@router.post("/dispatch/link-split")
def _enqueue_split_detail(request: Request, body: _SplitDetail):
    # 复用飞书触发入口的业务逻辑，不通过公网回调管理端，也不接受任意任务参数。
    from . import admin
    from fastapi import HTTPException  # 将非法渠道映射为明确的客户端错误。

    target = admin._channel_publish_target(body.channel)
    if not target or not body.shop.strip() or not body.link_no.strip():
        raise HTTPException(400, "请核对裂变渠道、店铺及链接编号")
    ref = dict(channel=body.channel, shop=body.shop, record_id=body.record_id, link_no=body.link_no)
    task = admin.AdminCreateDispatch(job=target[0], prepare_feishu=True, payload=ref,
                                    account_name=body.account_name, schedule_type="immediate")
    row = admin._create_dispatch(request, task, split=body)
    return {"task_id": row["task_id"]}


@router.post("/dispatch/renew")
def dispatch_renew(request: Request, body: RenewBody):
    """长任务执行中延长租约，避免被回收后再次领取。"""
    db = _db(request)
    with db.lock:
        row = store.renew_dispatch_lease(db.conn, body.task_id, body.run_id)
    return row or {"task_id": body.task_id, "renewed": False}
