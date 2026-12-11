# -*- coding: utf-8 -*-
"""FastAPI 应用工厂：CORS + 双队列路由 + 管理 API + 定时晋级。"""

from __future__ import annotations

# asyncio：后台 tick。
import asyncio

# contextlib：asynccontextmanager 做 lifespan。
from contextlib import asynccontextmanager

# logging：tick 异常。
import logging

# pathlib：临时测试库。
from pathlib import Path

# typing：AsyncIterator。
from typing import AsyncIterator

# fastapi / cors：
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from . import store, task_logs
from .db import Database
from .events import get_event_hub
from .managed_update import Coordinator, deployment_mode, docker_revision, paused as update_paused
from .seed import maybe_seed
from .server_log import capture_server_log
from .routers import admin, auth_api, dispatch, heartbeat, iam_admin, settings_api, tasks, ws
from .routers import managed_update

_log = logging.getLogger("taskhub_server")


def create_app(*, db_path: str | Path | None = None) -> FastAPI:
    """创建应用；可注入 db_path（单测用临时文件）。"""

    @asynccontextmanager
    async def runtime(app: FastAPI) -> AsyncIterator[None]:
        db = Database(db_path)
        maybe_seed(db.conn)
        app.state.db = db
        get_event_hub().bind_loop(asyncio.get_running_loop())

        async def _promote_loop() -> None:
            next_log_cleanup = 0.0
            while True:
                try:
                    with db.lock:
                        now = asyncio.get_running_loop().time()
                        if now >= next_log_cleanup:
                            # 启动即清理，之后每小时回收，SQLite 复用已释放的页。
                            next_log_cleanup = now + 3600
                            task_logs.cleanup(db.conn)
                            task_logs.cleanup_local()
                        # 排空期间不把仍可能在运行的过期租约当成已结束。
                        stats = {} if update_paused(db.conn) else store.maintenance_dispatch(db.conn)
                    if stats.get("reclaimed") or stats.get("promoted"):
                        _log.info(
                            "维护 reclaim=%s promote=%s",
                            stats.get("reclaimed"),
                            stats.get("promoted"),
                        )
                except Exception:  # noqa: BLE001
                    _log.exception("dispatch 维护 tick 失败")
                await asyncio.sleep(2)

        tick = asyncio.create_task(_promote_loop())
        stop_update = asyncio.Event()

        async def update_loop():
            coordinator = await asyncio.to_thread(Coordinator)
            while not stop_update.is_set():
                try:
                    await asyncio.to_thread(coordinator.tick, db)
                except Exception:
                    _log.exception("版本更新协调失败")
                try:
                    await asyncio.wait_for(stop_update.wait(), timeout=2)
                except TimeoutError:
                    continue

        update_tick = (
            asyncio.create_task(update_loop())
            if deployment_mode() != "disabled" else None
        )
        try:
            yield
        finally:
            tick.cancel()
            try:
                await tick
            except asyncio.CancelledError:
                pass
            if update_tick:
                stop_update.set()
                await update_tick
            db.close()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with capture_server_log():
            try:
                async with runtime(app):
                    db = app.state.db
                    with db.lock:
                        dispatch_count = db.conn.execute("SELECT COUNT(*) FROM dispatch_tasks").fetchone()[0]
                        product_count = db.conn.execute("SELECT COUNT(*) FROM product_tasks").fetchone()[0]
                    _log.info(
                        "TaskHub Server 已启动 db=%s 任务队列=%s 渠道队列=%s",
                        db.path.resolve(), dispatch_count, product_count,
                    )
                    yield
                    _log.info("TaskHub Server 正在停止")
            except Exception:
                _log.exception("TaskHub Server 生命周期异常")
                raise

    app = FastAPI(
        title="TaskHub Server",
        description="双队列调度网关：商品 /tasks + 设备 /dispatch",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    def health():
        revision = docker_revision()
        return {"ok": True, "revision": revision} if revision else {"ok": True}

    @app.middleware("http")
    async def log_dispatch_list(request: Request, call_next):
        if request.method != "GET" or request.url.path != "/api/admin/dispatch-tasks":
            return await call_next(request)
        try:
            response = await call_next(request)
        except Exception:
            _log.exception("任务列表请求失败")
            raise
        # 不记录请求头或筛选值，日志仅用于区分未请求、拒绝和查询为空。
        _log.info(
            "任务列表 HTTP %s items=%s filtered=%s",
            response.status_code,
            getattr(request.state, "dispatch_list_count", "-"),
            any(request.query_params.get(key) for key in ("q", "job", "status", "device_id")),
        )
        return response

    app.include_router(tasks.router)
    app.include_router(dispatch.router)
    app.include_router(heartbeat.router)
    app.include_router(managed_update.admin)
    app.include_router(managed_update.worker)
    app.include_router(auth_api.router)
    app.include_router(admin.router)
    app.include_router(iam_admin.router)
    # TEMP: queue_mode — remove when /tasks retired
    app.include_router(settings_api.admin_router)
    app.include_router(settings_api.worker_router)
    app.include_router(ws.router)
    return app


# uvicorn taskhub_server.app.main:app
app = create_app()
