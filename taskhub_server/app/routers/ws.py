# -*- coding: utf-8 -*-
"""WebSocket：任务状态实时推送。

鉴权：查询参数 ``token`` = JWT 或网关 X-Auth-Token。
事件：``task_updated`` / ``task_deleted`` / ``hello``。
"""

from __future__ import annotations

# asyncio：等待订阅事件，必要时把 MySQL 鉴权查询放到线程。
import asyncio

# json：
import json

# fastapi：
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from .. import iam
from ..auth import resolve_expected_token
from ..events import get_event_hub
from ..permissions import ALL_PERMISSIONS
from ..security import decode_access_token

router = APIRouter(tags=["ws"])


def _auth_ws(token: str, db) -> dict | None:
    raw = (token or "").strip()
    if not raw:
        expected = resolve_expected_token()
        if not expected:
            return {
                "auth_type": "dev",
                "permissions": list(ALL_PERMISSIONS),
            }
        return None
    expected = resolve_expected_token()
    if expected and raw == expected:
        return {"auth_type": "gateway", "permissions": list(ALL_PERMISSIONS)}
    try:
        payload = decode_access_token(raw)
        uid = int(payload.get("sub") or 0)
        with db.lock:
            user = iam.get_user_by_id(db.conn, uid)
            if not user or not user.get("enabled"):
                return None
            perms = iam.user_permissions(db.conn, uid)
        return {
            "auth_type": "jwt",
            "user_id": uid,
            "permissions": perms,
        }
    except Exception:  # noqa: BLE001
        return None


@router.websocket("/api/ws")
async def websocket_endpoint(websocket: WebSocket, token: str = ""):
    db = websocket.app.state.db
    principal = await asyncio.to_thread(_auth_ws, token, db) if db.backend == "mysql" else _auth_ws(token, db)
    if principal is None:
        await websocket.close(code=4401)
        return
    # 至少要能看任务或总览
    perms = set(principal.get("permissions") or [])
    if principal.get("auth_type") not in ("gateway", "dev"):
        if not (
            "dispatch:read" in perms
            or "dashboard:read" in perms
            or ("user:admin" in perms and "role:admin" in perms)
        ):
            await websocket.close(code=4403)
            return

    await websocket.accept()
    hub = get_event_hub()
    q = hub.subscribe()
    try:
        await websocket.send_json({"type": "hello", "ok": True})
        while True:
            # 同时等待业务事件与客户端 ping（忽略内容）
            get_task = asyncio.create_task(q.get())
            recv_task = asyncio.create_task(websocket.receive_text())
            done, pending = await asyncio.wait(
                {get_task, recv_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            if get_task in done:
                event = get_task.result()
                await websocket.send_json(event)
            if recv_task in done:
                try:
                    _ = recv_task.result()
                except WebSocketDisconnect:
                    break
                # 客户端任意文本视为 ping → pong
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        hub.unsubscribe(q)
