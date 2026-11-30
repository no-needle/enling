# -*- coding: utf-8 -*-
"""管理端 API：供 Vue 前端列表/创建/取消/统计。"""

from __future__ import annotations

# fastapi：
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from ..auth import require_token
from ..models import (
    AdminBatchDispatch,
    AdminCreateAccount,
    AdminCreateApp,
    AdminCreateDevice,
    AdminCreateDispatch,
    AdminCreateProduct,
    AdminCreateShop,
    AdminUpdateAccount,
    AdminUpdateApp,
    AdminUpdateDevice,
    AdminUpdateShop,
)
from .. import catalog, logs_view, store

router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    dependencies=[Depends(require_token)],
)


def _db(request: Request):
    return request.app.state.db


@router.get("/stats")
def admin_stats(request: Request):
    return store.stats(_db(request).conn)


@router.get("/apps")
def admin_list_apps(
    request: Request,
    enabled_only: bool = Query(False),
):
    """应用目录；创建任务时应选 enabled 应用。"""
    return {
        "items": store.list_apps(
            _db(request).conn, enabled_only=bool(enabled_only)
        )
    }


@router.post("/apps")
def admin_create_app(request: Request, body: AdminCreateApp):
    db = _db(request)
    try:
        row = store.create_app(
            db.conn,
            job_name=body.job_name,
            display_name=body.display_name,
            description=body.description,
            env_packages=body.env_packages,
            default_payload=body.default_payload,
            enabled=body.enabled,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.conn.commit()
    return row


@router.put("/apps/{job_name}")
def admin_update_app(request: Request, job_name: str, body: AdminUpdateApp):
    db = _db(request)
    row = store.update_app(
        db.conn,
        job_name,
        display_name=body.display_name,
        description=body.description,
        env_packages=body.env_packages,
        default_payload=body.default_payload,
        enabled=body.enabled,
    )
    if not row:
        raise HTTPException(404, "app not found")
    db.conn.commit()
    return row


@router.delete("/apps/{job_name}")
def admin_delete_app(request: Request, job_name: str):
    db = _db(request)
    ok = store.delete_app(db.conn, job_name)
    if not ok:
        raise HTTPException(404, "app not found")
    db.conn.commit()
    return {"ok": True, "job_name": job_name}


@router.get("/jobs")
def admin_list_jobs(request: Request):
    """兼容旧前端：返回已启用应用的 job_name 列表。"""
    items = store.list_apps(_db(request).conn, enabled_only=True)
    return {"items": [a["job_name"] for a in items]}


@router.get("/devices")
def admin_list_devices(request: Request, enabled_only: bool = Query(False)):
    return {
        "items": catalog.list_devices(
            _db(request).conn, enabled_only=bool(enabled_only)
        )
    }


@router.post("/devices")
def admin_create_device(request: Request, body: AdminCreateDevice):
    db = _db(request)
    with db.lock:
        try:
            row = catalog.create_device(
                db.conn,
                device_id=body.device_id,
                display_name=body.display_name,
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.put("/devices/{device_id}")
def admin_update_device(
    request: Request, device_id: str, body: AdminUpdateDevice
):
    db = _db(request)
    with db.lock:
        row = catalog.update_device(
            db.conn,
            device_id,
            display_name=body.display_name,
            note=body.note,
            enabled=body.enabled,
        )
        if not row:
            raise HTTPException(404, "device not found")
        db.conn.commit()
    return row


@router.delete("/devices/{device_id}")
def admin_delete_device(request: Request, device_id: str):
    db = _db(request)
    with db.lock:
        ok = catalog.delete_device(db.conn, device_id)
        if not ok:
            raise HTTPException(404, "device not found")
        db.conn.commit()
    return {"ok": True, "device_id": device_id}


@router.get("/shops")
def admin_list_shops(request: Request, enabled_only: bool = Query(False)):
    return {
        "items": catalog.list_shops(
            _db(request).conn, enabled_only=bool(enabled_only)
        )
    }


@router.post("/shops")
def admin_create_shop(request: Request, body: AdminCreateShop):
    db = _db(request)
    with db.lock:
        try:
            row = catalog.create_shop(
                db.conn,
                name=body.name,
                shop_key=body.shop_key,
                channel=body.channel,
                platform=body.platform,
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.put("/shops/{shop_key}")
def admin_update_shop(request: Request, shop_key: str, body: AdminUpdateShop):
    db = _db(request)
    with db.lock:
        row = catalog.update_shop(
            db.conn,
            shop_key,
            name=body.name,
            channel=body.channel,
            platform=body.platform,
            note=body.note,
            enabled=body.enabled,
        )
        if not row:
            raise HTTPException(404, "shop not found")
        db.conn.commit()
    return row


@router.delete("/shops/{shop_key}")
def admin_delete_shop(request: Request, shop_key: str):
    db = _db(request)
    with db.lock:
        ok = catalog.delete_shop(db.conn, shop_key)
        if not ok:
            raise HTTPException(404, "shop not found")
        db.conn.commit()
    return {"ok": True, "shop_key": shop_key}


@router.post("/shops/{shop_key}/accounts")
def admin_create_account(
    request: Request, shop_key: str, body: AdminCreateAccount
):
    db = _db(request)
    with db.lock:
        try:
            row = catalog.create_account(
                db.conn,
                shop_key,
                account_name=body.account_name,
                login_id=body.login_id,
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.put("/shop-accounts/{account_id}")
def admin_update_account(
    request: Request, account_id: int, body: AdminUpdateAccount
):
    db = _db(request)
    with db.lock:
        row = catalog.update_account(
            db.conn,
            account_id,
            account_name=body.account_name,
            login_id=body.login_id,
            note=body.note,
            enabled=body.enabled,
        )
        if not row:
            raise HTTPException(404, "account not found")
        db.conn.commit()
    return row


@router.delete("/shop-accounts/{account_id}")
def admin_delete_account(request: Request, account_id: int):
    db = _db(request)
    with db.lock:
        ok = catalog.delete_account(db.conn, account_id)
        if not ok:
            raise HTTPException(404, "account not found")
        db.conn.commit()
    return {"ok": True, "id": account_id}

@router.get("/product-tasks")
def admin_list_product(
    request: Request,
    channel: str | None = None,
    shop: str | None = None,
    status: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
):
    items = store.list_product_tasks(
        _db(request).conn,
        channel=channel,
        shop=shop,
        status=status,
        limit=limit,
    )
    return {"items": items}


@router.post("/product-tasks")
def admin_create_product(request: Request, body: AdminCreateProduct):
    db = _db(request)
    row = store.create_product_task(
        db.conn,
        channel=body.channel,
        shop=body.shop,
        link_no=body.link_no,
        record_id=body.record_id,
        extra=body.extra,
    )
    db.conn.commit()
    return row


@router.post("/product-tasks/{task_id}/cancel")
def admin_cancel_product(request: Request, task_id: str):
    db = _db(request)
    row = store.cancel_product(db.conn, task_id)
    db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    return row


@router.post("/product-tasks/{task_id}/requeue")
def admin_requeue_product(request: Request, task_id: str):
    db = _db(request)
    row = store.requeue_product_by_id(db.conn, task_id)
    db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    return row


@router.get("/dispatch-tasks")
def admin_list_dispatch(
    request: Request,
    device_id: str | None = None,
    status: str | None = None,
    job: str | None = None,
    q: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
):
    items = store.list_dispatch_tasks(
        _db(request).conn,
        device_id=device_id,
        status=status,
        job=job,
        q=q,
        limit=limit,
    )
    return {"items": items}


@router.post("/dispatch-tasks")
def admin_create_dispatch(request: Request, body: AdminCreateDispatch):
    db = _db(request)
    with db.lock:
        app = store.get_app_by_job(db.conn, body.job)
        if not app or not app.get("enabled"):
            raise HTTPException(
                400,
                f"请先在「应用」中添加并启用：{body.job}",
            )
        pkgs = list(body.env_packages) if body.env_packages else list(
            app.get("env_packages") or []
        )
        payload = dict(body.payload) if body.payload else dict(
            app.get("default_payload") or {}
        )
        try:
            row = store.create_dispatch_task(
                db.conn,
                job=body.job,
                payload=payload,
                env_packages=pkgs,
                device_id=body.device_id,
                assign_device=body.assign_device,
                priority=body.priority,
                schedule_type=body.schedule_type,
                schedule_expr=body.schedule_expr,
                shop_key=body.shop_key,
                account_name=body.account_name,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.post("/dispatch-tasks/batch")
def admin_batch_dispatch(request: Request, body: AdminBatchDispatch):
    db = _db(request)
    with db.lock:
        try:
            result = store.batch_dispatch(
                db.conn, action=body.action, task_ids=body.task_ids
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return result


@router.post("/dispatch-tasks/{task_id}/cancel")
def admin_cancel_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        row = store.cancel_dispatch(db.conn, task_id)
        db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    return row


@router.post("/dispatch-tasks/{task_id}/pause")
def admin_pause_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        row = store.pause_dispatch(db.conn, task_id)
        db.conn.commit()
    if not row or row.get("status") != "已暂停":
        raise HTTPException(400, "仅计划中/排队中可暂停")
    return row


@router.post("/dispatch-tasks/{task_id}/requeue")
def admin_requeue_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        row = store.requeue_dispatch_by_id(db.conn, task_id)
        db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    return row


@router.post("/dispatch-tasks/{task_id}/run-now")
def admin_run_now_dispatch(request: Request, task_id: str):
    """立即执行：计划中/暂停/排队/失败/成功 → 立刻排队可领。"""
    db = _db(request)
    with db.lock:
        before = store.get_dispatch_by_id(db.conn, task_id)
        if not before:
            raise HTTPException(404, "task not found")
        if before.get("status") == "执行中":
            raise HTTPException(400, "任务执行中，请先重启或等待完成")
        row = store.run_now_dispatch(db.conn, task_id)
        db.conn.commit()
    if not row or row.get("status") != "排队中":
        raise HTTPException(400, "当前状态不可立即执行")
    return row


@router.delete("/dispatch-tasks/{task_id}")
def admin_delete_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        ok = store.delete_dispatch(db.conn, task_id)
        db.conn.commit()
    if not ok:
        raise HTTPException(404, "task not found")
    return {"ok": True, "task_id": task_id}


@router.get("/logs/apps")
def admin_log_apps():
    return {"items": logs_view.list_log_apps()}


@router.get("/logs")
def admin_log_files(
    app: str = Query(..., description="日志子目录名，如 doudian_publish"),
    limit: int = Query(100, ge=1, le=500),
):
    try:
        return {"items": logs_view.list_log_files(app, limit=limit)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/logs/content")
def admin_log_content(
    app: str = Query(...),
    file: str = Query(..., description="文件名 *.log"),
    tail_lines: int = Query(500, ge=1, le=5000),
):
    try:
        return logs_view.read_log_file(app, file, tail_lines=tail_lines)
    except FileNotFoundError:
        raise HTTPException(404, "log not found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
