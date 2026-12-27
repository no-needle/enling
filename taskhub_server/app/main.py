# -*- coding: utf-8 -*-
"""组装 FastAPI 双队列和后台维护。数据库保存任务，Redis 通知等待者回查。"""

from __future__ import annotations

# asyncio：后台 tick。
import asyncio

# contextlib：asynccontextmanager 做 lifespan。
from contextlib import asynccontextmanager

# logging：tick 异常。
import logging
# time：用单调时钟判断 Docker 更新代理的心跳是否有效。
import time

# pathlib：临时测试库。
from pathlib import Path

# typing：AsyncIterator。
from typing import AsyncIterator

# FastAPI：应用工厂与健康探测；CORS 中间件处理浏览器跨域请求。
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from . import server_options  # 在路由及数据库导入前加载控制台保存的配置。
server_options._apply()

from . import store, task_logs, settings
from .db import Database, server_config
from .events import get_event_hub, redis_settings
from . import managed_update as update_state
from .managed_update import Coordinator, deployment_mode, docker_revision
from .seed import maybe_seed
from .server_log import capture_server_log
from .routers import admin, auth_api, dispatch, heartbeat, iam_admin, preview, settings_api, tasks, ws
from .routers import managed_update, plugins

_log = logging.getLogger("taskhub_server")


def create_app(*, db_path: str | Path | None = None) -> FastAPI:
    """创建应用；可注入 db_path（单测用临时文件）。"""

    @asynccontextmanager
    async def runtime(app: FastAPI) -> AsyncIterator[None]:
        db = Database(db_path)
        app.state.db = db
        hub = get_event_hub()
        hub.bind_loop(asyncio.get_running_loop())

        def load_task(task_id: str):
            with db.lock:
                return store.get_dispatch_by_id(db.conn, task_id)

        try:
            with db.lock:
                maybe_seed(db.conn, enable_examples=db.backend == "sqlite")
                # 只在首次升级时恢复旧关系。与调度使用同一个写锁，避免多个服务同时迁移。
                db.conn.execute("BEGIN IMMEDIATE")
                if not settings.get_setting(db.conn, "workflow_migration_v1"):
                    store._restore_workflows(db.conn)
                    settings.set_setting(db.conn, "workflow_migration_v1", {"done": True})
                db.conn.commit()
            # 显式注入 SQLite 文件的测试与真实 Redis 服务隔离。
            config = server_config() if db.backend == "mysql" else {}
            url, channel = redis_settings(config)
            if url:
                await hub.start_redis(url, channel, load_task=load_task)
            elif db.backend == "mysql":
                _log.info("Redis 未配置，队列继续通过数据库回查")
        except BaseException:
            await hub.stop_redis()
            db.close()
            raise

        stop_maintenance = asyncio.Event()
        server_updates = deployment_mode() != "disabled"

        async def _promote_loop() -> None:
            next_log_cleanup = 0.0
            loop = asyncio.get_running_loop()

            def maintain(cleanup_due: bool):
                with db.lock:
                    # 即使本机不托管 Server 更新，也允许单独升级 Worker。复用队列维护循环
                    # 给失联的设备计时，避免没有宿主机代理时一直停在等待或重启中。
                    state = update_state.read(db.conn)
                    if not server_updates:
                        update_state._tick_workers(db.conn, state)
                    if cleanup_due:
                        task_logs.cleanup(db.conn)
                        task_logs.cleanup_local()
                    # 排空期间不把可能仍在运行的过期租约当成已结束。
                    return {} if update_state._server_active(state) else store.maintenance_dispatch(db.conn)

            while not stop_maintenance.is_set():
                try:
                    now = loop.time()
                    cleanup_due = now >= next_log_cleanup
                    if cleanup_due:
                        next_log_cleanup = now + 3600
                    stats = await asyncio.to_thread(maintain, cleanup_due)
                    if any(stats.get(key) for key in ("expired", "reclaimed", "promoted")):
                        # 维护批次改变若干任务状态，浏览器只需要按当前页补一次。
                        hub.publish({"type": "task_resync"})
                    elif stats.get("product_reclaimed"):
                        hub.publish({"type": "queue_changed"})
                    if any(stats.values()):
                        _log.info(
                            "队列维护 过期=%s 任务回收=%s 渠道回收=%s 晋级=%s",
                            stats.get("expired"), stats.get("reclaimed"),
                            stats.get("product_reclaimed"), stats.get("promoted"),
                        )
                except Exception:  # noqa: BLE001
                    _log.exception("dispatch 维护 tick 失败")
                try:
                    await asyncio.wait_for(stop_maintenance.wait(), timeout=2)
                except TimeoutError:
                    continue

        tick = asyncio.create_task(_promote_loop())
        stop_update = asyncio.Event()

        async def update_loop():
            coordinator = await asyncio.to_thread(Coordinator)
            while not stop_update.is_set():
                try:
                    seen = getattr(app.state, "docker_update_last_seen", None)
                    docker_ready = seen is not None and time.monotonic() - seen < 30 and bool(docker_revision())
                    await asyncio.to_thread(coordinator.tick, db, docker_ready=docker_ready)
                except Exception:
                    _log.exception("版本更新协调失败")
                try:
                    await asyncio.wait_for(stop_update.wait(), timeout=2)
                except TimeoutError:
                    continue

        update_tick = (
            asyncio.create_task(update_loop())
            if server_updates else None
        )
        try:
            yield
        finally:
            # 等线程中的维护完成再关数据库，避免仍在执行的游标使用已关闭连接。
            stop_maintenance.set()
            stop_update.set()
            await tick
            if update_tick:
                await update_tick
            await hub.stop_redis()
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
                        "恩零 Server 已启动 db=%s 任务队列=%s 渠道队列=%s",
                        db.backend, dispatch_count, product_count,
                    )
                    yield
                    _log.info("恩零 Server 正在停止")
            except Exception:
                _log.exception("恩零 Server 生命周期异常")
                raise

    app = FastAPI(
        title="恩零 Server",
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
    def health(request: Request):
        try:
            request.app.state.db.check()
        except Exception as exc:
            _log.warning("恩零数据库健康探测失败（%s）", type(exc).__name__)
            raise HTTPException(503, "恩零数据库暂不可用") from None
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
    app.include_router(preview.router)
    for router in (plugins.admin, plugins.worker, plugins.market, plugins.forms_router):
        app.include_router(router)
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
