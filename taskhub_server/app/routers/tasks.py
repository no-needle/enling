# -*- coding: utf-8 -*-
"""商品队列 API：对齐 ``common.taskhub.TaskHubClient``。"""

from __future__ import annotations

# asyncio：把 MySQL 的阻塞领取操作移出事件循环。
import asyncio

# time：deadline。
import time

# fastapi：
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from ..auth import require_token
from ..db import STATUS_QUEUED
from ..events import get_event_hub
from ..models import AckBody, ProductRequeueBody, ProductStatusBody
from .. import managed_update, store

router = APIRouter(tags=["product-tasks"], dependencies=[Depends(require_token)])


def _db(request: Request):
    return request.app.state.db


@router.get("/tasks/next")
async def tasks_next(
    request: Request,
    channel: str = Query(...),
    shop: str = Query(...),
    consumer: str = Query(""),
    timeout: float = Query(20, ge=0, le=120),
):
    """取一条排队中商品任务；空队列长轮询，仍空则 204。"""
    db = _db(request)
    hub = get_event_hub()
    deadline = time.monotonic() + float(timeout)

    def claim():
        # 与管理端导入共用写锁，避免兼容客户端同时领走正在导入的商品。
        with db.lock:
            task = None
            if not managed_update.paused(db.conn, consumer):
                task = store.take_product_task(
                    db.conn, channel=channel, shop=shop, consumer=consumer
                )
            db.conn.commit()
            return task

    while True:
        generation = hub.queue_generation()
        task = await asyncio.to_thread(claim) if db.backend == "mysql" else claim()
        if task:
            return task
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return Response(status_code=204)
        await hub.wait_for_queue_change(generation, min(remaining, 0.4))


@router.post("/tasks/ack")
def tasks_ack(request: Request, body: AckBody):
    db = _db(request)
    with db.lock:
        current = store.get_product_by_id(db.conn, body.task_id)
        if current and current.get("run_id") and not (body.run_id or "").strip():
            # Worker 不能借用管理端无批次号的取消入口。
            raise HTTPException(409, "商品任务回报缺少 run_id")
        row = store.ack_product_task(
            db.conn,
            body.task_id,
            ok=body.ok,
            error=body.error,
            run_id=body.run_id,
        )
        db.conn.commit()
    return row or {"task_id": body.task_id, "ok": body.ok}


@router.post("/tasks/renew")
def tasks_renew(request: Request, body: AckBody):
    """商品任务执行中延长租约。只认 task_id + run_id。"""
    db = _db(request)
    with db.lock:
        row = store.renew_product_lease(db.conn, body.task_id, body.run_id or "")
        db.conn.commit()
    return row or {"task_id": body.task_id, "renewed": False}


@router.get("/task-statuses")
def task_statuses(
    request: Request,
    channel: str = Query(...),
    shop: str = Query(...),
    status: str | None = Query(None),
    limit: int = Query(200, ge=1, le=1000),
):
    db = _db(request)
    with db.lock:
        items = store.list_product_tasks(
            db.conn, channel=channel, shop=shop, status=status, limit=limit
        )
    return {"items": items}


@router.post("/task-status")
def task_status(request: Request, body: ProductStatusBody):
    db = _db(request)
    with db.lock:
        row = store.set_product_status(
            db.conn,
            channel=body.channel,
            shop=body.shop,
            link_no=body.link_no,
            status=body.status,
            note=body.note,
        )
        db.conn.commit()
    if row and row.get("status") == STATUS_QUEUED:
        get_event_hub().publish({"type": "queue_changed"})
    return row or {"ok": True}


@router.post("/tasks/requeue")
def tasks_requeue(request: Request, body: ProductRequeueBody):
    db = _db(request)
    with db.lock:
        if managed_update.paused(db.conn):
            raise HTTPException(409, "维护期间暂不可重置渠道任务")
        row = store.requeue_product(
            db.conn, channel=body.channel, shop=body.shop, link_no=body.link_no
        )
        db.conn.commit()
    if row and row.get("status") == STATUS_QUEUED:
        get_event_hub().publish({"type": "queue_changed"})
    return row or {"ok": True}
