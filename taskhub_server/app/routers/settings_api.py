# -*- coding: utf-8 -*-
"""队列模式等网关设置。

TEMP: product queue mode — remove when /tasks retired
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..auth import require_perm, require_token
from .. import settings as hub_settings

admin_router = APIRouter(prefix="/api/admin/settings", tags=["settings"])
worker_router = APIRouter(
    prefix="/api/worker",
    tags=["worker"],
    dependencies=[Depends(require_token)],
)


class QueueModeBody(BaseModel):
    mode: str = Field(description="dispatch | product")
    product_channel: str = ""
    product_shop: str = ""


@admin_router.get(
    "/queue-mode",
    dependencies=[Depends(require_perm("dashboard:read"))],
)
def admin_get_queue_mode(request: Request):
    db = request.app.state.db
    with db.lock:
        return hub_settings.get_queue_mode(db.conn)


@admin_router.put(
    "/queue-mode",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_put_queue_mode(request: Request, body: QueueModeBody):
    db = request.app.state.db
    with db.lock:
        try:
            row = hub_settings.set_queue_mode(
                db.conn,
                mode=body.mode,
                product_channel=body.product_channel,
                product_shop=body.product_shop,
            )
            db.conn.commit()
        except ValueError as exc:
            db.conn.rollback()
            raise HTTPException(400, str(exc)) from exc
    return row


@worker_router.get("/queue-mode")
def worker_get_queue_mode(request: Request):
    """Worker 用 X-Auth-Token 读取当前取数模式。"""
    db = request.app.state.db
    with db.lock:
        return hub_settings.get_queue_mode(db.conn)
