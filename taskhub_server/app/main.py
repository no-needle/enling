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
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import store, task_logs
from .db import Database
from .events import get_event_hub
from .feishu_preparation import prepare_next
from .seed import maybe_seed
from .routers import admin, auth_api, dispatch, heartbeat, iam_admin, settings_api, tasks, ws

_log = logging.getLogger("taskhub_server")


def create_app(*, db_path: str | Path | None = None) -> FastAPI:
    """创建应用；可注入 db_path（单测用临时文件）。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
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
                        stats = store.maintenance_dispatch(db.conn)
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
        async def _prepare_loop() -> None:
            while True:
                try:
                    # I/O 交给线程，避免规格表分页等待阻塞网关和心跳。
                    await asyncio.to_thread(prepare_next, db.path)
                except Exception:  # noqa: BLE001
                    _log.exception("飞书准备任务调度失败")
                await asyncio.sleep(2)

        prep = asyncio.create_task(_prepare_loop())
        try:
            yield
        finally:
            tick.cancel()
            prep.cancel()
            try:
                await tick
            except asyncio.CancelledError:
                pass
            try:
                await prep
            except asyncio.CancelledError:
                pass
            db.close()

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
        return {"ok": True}

    app.include_router(tasks.router)
    app.include_router(dispatch.router)
    app.include_router(heartbeat.router)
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
