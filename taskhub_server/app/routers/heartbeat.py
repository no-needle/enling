# -*- coding: utf-8 -*-
"""设备 / RPA 心跳上报（Worker 定时调用）。"""

from __future__ import annotations

# fastapi：
from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth import require_token
from ..models import HeartbeatDeviceBody, HeartbeatRpaBody
from .. import catalog

router = APIRouter(
    prefix="/api/heartbeat",
    tags=["heartbeat"],
    dependencies=[Depends(require_token)],
)


def _db(request: Request):
    return request.app.state.db


@router.post("/device")
def post_device_heartbeat(request: Request, body: HeartbeatDeviceBody):
    """设备主机在线心跳。"""
    db = _db(request)
    with db.lock:
        try:
            row = catalog.heartbeat_device(
                db.conn, body.device_id, meta=body.meta
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.post("/rpa")
def post_rpa_heartbeat(request: Request, body: HeartbeatRpaBody):
    """设备上 RPA/调度服务心跳。"""
    db = _db(request)
    with db.lock:
        try:
            row = catalog.heartbeat_rpa(
                db.conn,
                body.device_id,
                service=body.service,
                meta=body.meta,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row
