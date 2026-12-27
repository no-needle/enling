# -*- coding: utf-8 -*-
"""队列模式和按应用、店铺共享的上架渠道设置。

TEMP: product queue mode — remove when /tasks retired
"""

from __future__ import annotations

import json  # 批量解析网关配置表中的 JSON，避免每次列表刷新都逐店查询。

# FastAPI 负责路由、权限检查和错误状态码。
from fastapi import APIRouter, Depends, HTTPException, Request, Response
# Pydantic 在写库前限制批量操作范围并校验输入。
from pydantic import BaseModel, Field

from .. import server_options
from ..db import server_config
from ..auth import require_perm, require_token
from .. import catalog, store, settings as hub_settings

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

# 沿用 hub_settings，每家店一个键。店名变化不影响原设置，也不会覆盖其他设备的选择。
_CHANNELS = {"doudian_publish": "抖音", "pdd_publish": "拼多多", "tmall_publish": "天猫"}


def _enabled(conn, job):
    # 旧抖店已上线店铺降级，升级时延续旧状态；其他平台需显式打开。
    if job not in _CHANNELS:
        return False
    saved = hub_settings.get_setting(conn, f"{job}:downgrade")
    if saved is None:
        return job == "doudian_publish" and store.get_app_by_job(conn, job) is not None
    return saved.get("enabled") is True


def _app_mode(conn, row, enabled=None):
    job = row["job_name"]
    if job in _CHANNELS and enabled is not None:
        hub_settings.set_setting(conn, f"{job}:downgrade", {"enabled": enabled})
    return {**row, "downgrade_enabled": _enabled(conn, job)}


def _validate_mode(job, enabled):
    if job not in _CHANNELS and enabled:
        raise HTTPException(400, "只有抖店、拼多多、天猫上架应用支持降级")


_MODE_PATH = "/doudian-publish-modes"
_MODE_PERMS = [Depends(require_perm("app:read", "shop:read"))]


class _ModeChange(BaseModel):
    shop_ids: list[int] = Field(default_factory=list, max_length=500)
    shop: str = Field(default="", max_length=255)
    browser: bool


def _shops(conn, job, name=""):
    channel = _CHANNELS[job]
    # 复用任务分发的渠道匹配逻辑，只返回配置页需要的字段，不查询账号或密码。
    shops = [s for s in catalog.list_shops(conn, with_accounts=False) if s["channel"] == channel]
    if name:
        match = store._match_channel_shop(shops, name, channel)
        if not match:
            raise HTTPException(404, "请在账号管理核对当前渠道的店铺全名")
        return [match]
    return shops


def _mode_settings(conn, job):
    # MySQL 的 key 是保留字，反引号在测试用 SQLite 中也有效。
    rows = conn.execute("SELECT `key`, value_json FROM hub_settings WHERE `key` LIKE ?",
                        (f"{job}:mode:%",)).fetchall()
    result = {}
    for row in rows:
        try:
            result[row["key"]] = json.loads(row["value_json"])
        except (ValueError, TypeError):
            result[row["key"]] = {}
    return result


def _mode_row(conn, job, shop, *, cache=None, browser=None, source=""):
    key = f"{job}:mode:{shop['id']}"
    current = hub_settings.get_setting(conn, key) if cache is None else cache.get(key)
    if current is not None and (not isinstance(current, dict) or not isinstance(current.get("browser"), bool)):
        raise HTTPException(409, "上架渠道配置异常，请核对网关设置")
    current = current or {"browser": False, "source": "", "changed_at": ""}
    # 重复点击或两台设备同时报告拒绝时保留首次变更的时间和原因。
    if browser is not None and current["browser"] != browser:
        current = hub_settings.set_setting(conn, key, {
            "browser": browser, "source": source, "changed_at": store._now(),
        })
    return {"id": shop["id"], "name": shop["name"], "browser": current["browser"],
            "source": current.get("source", ""), "changed_at": current.get("changed_at", "")}


@admin_router.get(_MODE_PATH, dependencies=_MODE_PERMS)
@admin_router.get("/publish-modes/{job}", dependencies=_MODE_PERMS)
def _list_modes(request: Request, shop: str = "", job: str = "doudian_publish"):
    db = request.app.state.db
    _validate_mode(job, True)
    with db.lock:
        if not _enabled(db.conn, job):
            # 关闭后忽略历史选择，连未登记店名也不应影响原提交流程。
            return {"enabled": False, "items": [{"name": shop, "browser": False}] if shop else []}
        cache = None if shop else _mode_settings(db.conn, job)
        return {"enabled": True, "items": [_mode_row(db.conn, job, s, cache=cache)
                                          for s in _shops(db.conn, job, shop)]}


def _change_modes(request, body, source, job="doudian_publish"):
    _validate_mode(job, True)
    db = request.app.state.db
    ids = set(body.shop_ids)
    if bool(ids) == bool(body.shop.strip()):
        raise HTTPException(400, "请指定店名或选择店铺")
    with db.lock:
        conn = db.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            # 写入前在同一事务重新核对开关，拒绝旧页面和迟到的自动上报。
            if not _enabled(conn, job):
                raise HTTPException(409, "该应用未开启降级，请先编辑应用")
            targets = _shops(conn, job, body.shop.strip())
            if ids:
                targets = [s for s in targets if s["id"] in ids]
                if len(targets) != len(ids):
                    raise HTTPException(400, "所选店铺不存在或渠道不匹配，请刷新后重试")
            cache = _mode_settings(conn, job) if len(targets) > 1 else None
            rows = [_mode_row(conn, job, s, cache=cache, browser=body.browser, source=source) for s in targets]
            conn.commit()
            return {"items": rows}
        except Exception:
            conn.rollback()
            raise


@admin_router.put(_MODE_PATH, dependencies=[*_MODE_PERMS, Depends(require_perm("app:write"))])
@admin_router.put("/publish-modes/{job}", dependencies=[*_MODE_PERMS, Depends(require_perm("app:write"))])
def _manual_modes(request: Request, body: _ModeChange, job: str = "doudian_publish"):
    return _change_modes(request, body, "manual", job)


@worker_router.post(_MODE_PATH, dependencies=[Depends(require_perm("app:write", "shop:read"))])
def _report_refusal(request: Request, body: _ModeChange):
    # 自动上报仅接受单店降级，不能通过上报批量切换或恢复 API。
    if not body.browser or not body.shop.strip() or body.shop_ids:
        raise HTTPException(400, "仅支持单店上报通道拒绝")
    return _change_modes(request, body, "automatic")
# 服务器配置可更换网关和签名密钥，因此只允许已登录的双权限管理员，设备令牌不能代理操作。
async def _server_admin(principal=Depends(require_perm("user:admin","role:admin"))):
    if principal.get("auth_type") != "jwt":
        raise HTTPException(403, "请使用管理员账号登录")

@admin_router.get("/server", dependencies=[Depends(_server_admin)])
def _server_options(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return server_options._view(server_config())

@admin_router.put("/server", dependencies=[Depends(_server_admin)])
def _save_options(body: dict):
    try:
        server_options._save(body)
    except ValueError:
        raise HTTPException(422, "请检查地址、端口、时间和密钥格式") from None
    except OSError:
        raise HTTPException(503, "服务器配置目录不可写") from None
    return {"restart": True}

