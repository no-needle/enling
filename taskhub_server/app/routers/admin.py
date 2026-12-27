# -*- coding: utf-8 -*-
"""管理端 API，提供列表、任务管理和渠道队列导入。"""

from __future__ import annotations

# json 序列化调度参数；os 读取部署环境变量；pathlib 定位本地开发配置。
import json
import os
from pathlib import Path
# urllib.parse：检查 MeshCentral 入口的 HTTPS 地址。
from urllib.parse import urlsplit

# python-dotenv 读取本地配置，避免把旧队列凭据混入网关自身的环境变量。
from dotenv import dotenv_values

# FastAPI 提供路由、权限依赖与 HTTP 错误响应。
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from common.taskhub import TaskHubClient, TaskHubError

from ..auth import _is_super_admin, require_admin, require_any_perm, require_perm
from ..db import FEISHU_PREP_JOB, STATUS_FAIL, STATUS_IMPORTED, STATUS_PAUSED, STATUS_QUEUED, STATUS_RUNNING, STATUS_SCHEDULED
from ..events import get_event_hub, publish_task_event
from ..mesh_desktop import desktop_url
from apps.feishu.prepare_product import JOB_NAME as PREPARE_PRODUCT_JOB

from ..store import create_feishu_preparation
from ..models import (
    WorkflowPlan,
    AdminBatchDispatch,
    AdminCopyLegacyProduct,
    AdminCreateAccount,
    AdminCreateApp,
    AdminCreateDevice,
    AdminCreateDispatch,
    AdminCreateProduct,
    AdminCreateChannel,
    AdminCreateShop,
    AdminImportProduct,
    AdminUpdateAccount,
    AdminUpdateApp,
    AdminUpdateDevice,
    AdminUpdateDispatchPayload,
    AdminUpdateShop,
)
from .. import catalog, logs_view, managed_update, settings, store, task_logs
from . import server_memory, settings_api

router = APIRouter(
    prefix="/api/admin",
    tags=["admin"],
    lifespan=server_memory.monitor,
    dependencies=[Depends(require_admin)],
)


def _db(request: Request):
    return request.app.state.db


def _hourly_results(conn):
    """总览按结束时间统计最近 24 个整点时段。一次重跑是一次执行，未结束的批次不提前计入。"""
    now = store.utc_now().timestamp()
    first = int(now // 3600) - 23
    hours = [{"start": hour * 3600, "succeeded": 0, "failed": 0} for hour in range(first, first + 24)]
    # 先用时间索引限定范围，再分组。避免数据库时区干扰，浏览器负责把时间戳转为北京时间。
    bucket = "FLOOR(finished_at / 3600)" if getattr(conn, "dialect", "") == "mysql" else "CAST(finished_at / 3600 AS INTEGER)"
    for row in conn.execute(
        f"""SELECT {bucket} AS hour_id, status, COUNT(*) AS n FROM dispatch_log_runs
            WHERE finished_at BETWEEN ? AND ? AND status IN ('成功', '失败')
            GROUP BY hour_id, status""", (first * 3600, now),
    ):
        key = "succeeded" if row["status"] == "成功" else "failed"
        hours[int(row["hour_id"]) - first][key] = int(row["n"])
    return hours


def _overview_load(conn, result, principal):
    """用聚合结果展示应用及在线设备占用，避免总览下载任务参数、设备配置和账号信息。"""
    permissions = set(principal.get("permissions") or [])
    admin = _is_super_admin(principal)
    running, owners = {}, {}
    counts = result["dispatch"]
    # 取消和重启尚未确认时仍占并发名额，但状态卡片需与任务列表的筛选口径相同。
    for row in conn.execute(
        """SELECT job, consumer, COUNT(*) AS n,
                  SUM(CASE WHEN error='cancel_requested' THEN 1 ELSE 0 END) AS cancelling,
                  SUM(CASE WHEN error='restart_requested' THEN 1 ELSE 0 END) AS restarting
           FROM dispatch_tasks WHERE status=? GROUP BY job, consumer""", (STATUS_RUNNING,),
    ):
        job, owner = row["job"], row["consumer"]
        running[job] = running.get(job, 0) + int(row["n"])
        owners[owner] = owners.get(owner, 0) + int(row["n"])
        for status, key in (("取消中", "cancelling"), ("重启中", "restarting")):
            if row[key]:
                counts[status] = counts.get(status, 0) + int(row[key])
                counts[STATUS_RUNNING] -= int(row[key])

    if admin or "app:read" in permissions:
        waiting = {r["job"]: int(r["n"]) for r in conn.execute(
            "SELECT job, COUNT(*) AS n FROM dispatch_tasks WHERE status=? GROUP BY job", (STATUS_QUEUED,),
        )}
        result["applications"] = [
            {"job": r["job_name"], "name": r["display_name"] or r["job_name"], "enabled": bool(r["enabled"]),
             "limit": r["max_concurrency"], "running": running.get(r["job_name"], 0), "queued": waiting.get(r["job_name"], 0)}
            for r in conn.execute("SELECT job_name, display_name, max_concurrency, enabled FROM apps ORDER BY id")
        ]
    if admin or "device:read" in permissions:
        devices = catalog.list_devices(conn)
        online = [d for d in devices if d["enabled"] and d["device_online"]]
        result["devices"] = {
            "online": len(online), "enabled": sum(d["enabled"] for d in devices),
            "busy": sum(d["device_id"] in owners for d in online),
            "used": sum(owners.get(d["device_id"], 0) for d in online),
            "capacity": sum(d["max_concurrency"] for d in online),
        }


@router.get("/stats")
def admin_stats(request: Request, response: Response, principal: dict = Depends(require_perm("dashboard:read"))):
    db = _db(request)
    with db.lock:
        result = store.stats(db.conn)
        result["hourly"] = _hourly_results(db.conn)
        _overview_load(db.conn, result, principal)
    # 本地计数不能当作旧网关总数，也不应在每次任务推送时请求远端渠道列表。
    result["channel_source"] = "legacy" if _legacy_product_url() else "local"
    response.headers["Cache-Control"] = "no-store"
    return result


@router.get("/server-memory", dependencies=[Depends(require_perm("dashboard:read"))])
async def admin_server_memory(request: Request, response: Response):
    """总览按固定周期读取快照，任务事件触发的高频 stats 请求无需携带一天的曲线。"""
    response.headers["Cache-Control"] = "no-store"
    return server_memory.snapshot(request.app)


@router.get("/apps", dependencies=[Depends(require_perm("app:read"))])
def admin_list_apps(
    request: Request,
    enabled_only: bool = Query(False),
):
    """应用目录；创建任务时应选 enabled 应用。"""
    db = _db(request)
    with db.lock:
        return {"items": [settings_api._app_mode(db.conn, row)
                          for row in store.list_apps(db.conn, enabled_only=bool(enabled_only))]}


def _check_app_capacity_storage(db, value: int | None) -> None:
    """仅检查数据库能否原样保存输入值，避免整数溢出导致创建或编辑返回 500。"""
    # 生产库 apps.max_concurrency 是有符号 INT，测试库 SQLite INTEGER 是有符号 64 位。
    # 保留一位符号位，具体能同时运行多少任务由设备和应用配置决定。
    bits = 32 if db.backend == "mysql" else 64
    if value is not None and value.bit_length() >= bits:
        raise HTTPException(422, "全局并发上限超出当前数据库的整数存储范围")


@router.post("/apps", dependencies=[Depends(require_perm("app:write"))])
def admin_create_app(request: Request, body: AdminCreateApp):
    db = _db(request)
    _check_app_capacity_storage(db, body.max_concurrency)
    settings_api._validate_mode(body.job_name, body.downgrade_enabled)
    # 应用和降级开关一起提交，避免并发设备读到只保存了一半的配置。
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = store.create_app(
                conn,
                job_name=body.job_name,
                display_name=body.display_name,
                description=body.description,
                env_packages=body.env_packages,
                default_payload=body.default_payload,
                max_concurrency=body.max_concurrency,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        row = settings_api._app_mode(conn, row, bool(body.downgrade_enabled))
    return row


@router.put("/apps/{job_name}", dependencies=[Depends(require_perm("app:write"))])
def admin_update_app(request: Request, job_name: str, body: AdminUpdateApp):
    db = _db(request)
    _check_app_capacity_storage(db, body.max_concurrency)
    settings_api._validate_mode(job_name, body.downgrade_enabled)
    # 应用和降级开关一起提交，避免并发设备读到只保存了一半的配置。
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = store.update_app(
            conn,
            job_name,
            display_name=body.display_name,
            description=body.description,
            env_packages=body.env_packages,
            default_payload=body.default_payload,
            max_concurrency=body.max_concurrency,
            enabled=body.enabled,
        )
        if not row:
            raise HTTPException(404, "app not found")
        row = settings_api._app_mode(conn, row, body.downgrade_enabled)
    return row


@router.delete("/apps/{job_name}", dependencies=[Depends(require_perm("app:write"))])
def admin_delete_app(request: Request, job_name: str):
    db = _db(request)
    # 应用和降级开关一起提交，避免并发设备读到只保存了一半的配置。
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ok = store.delete_app(conn, job_name)
        if not ok:
            raise HTTPException(404, "app not found")
        if job_name in settings_api._CHANNELS:
            # 应用名含下划线，精确比较前缀，避免 LIKE 通配符误删相似键。
            prefix = f"{job_name}:mode:"
            conn.execute("DELETE FROM hub_settings WHERE `key` = ? OR substr(`key`,1,?) = ?",
                         (f"{job_name}:downgrade", len(prefix), prefix))
    return {"ok": True, "job_name": job_name}


@router.get("/jobs", dependencies=[Depends(require_perm("app:read"))])
def admin_list_jobs(request: Request):
    """兼容旧前端：返回已启用应用的 job_name 列表。"""
    db = _db(request)
    with db.lock:
        items = store.list_apps(db.conn, enabled_only=True)
    return {"items": [a["job_name"] for a in items]}


@router.get("/devices")
def admin_list_devices(request: Request, enabled_only: bool = Query(False),
                       principal: dict = Depends(require_perm("device:read"))):
    db = _db(request)
    with db.lock:
        items = catalog.list_devices(db.conn, enabled_only=bool(enabled_only))
        # 按实际执行设备一次归集占用，只有设备权限时只返回数量。
        details = principal.get("auth_type") != "jwt" or "dispatch:read" in (principal.get("permissions") or [])
        active = {}
        for row in db.conn.execute("SELECT consumer, task_id, job FROM dispatch_tasks WHERE status=?", (STATUS_RUNNING,)):
            active.setdefault(row["consumer"], []).append({"task_id": row["task_id"], "job": row["job"]})
        for item in items:
            runs = active.get(item["device_id"], [])
            item["active_count"] = len(runs)
            if details:
                item["running_tasks"] = runs
        return {"items": items}


@router.post("/devices/{device_id}/remote-desktop")
def admin_remote_desktop(
    request: Request,
    response: Response,
    device_id: str,
    principal: dict = Depends(require_perm("device:read", "device:write")),
    preview: bool = False,
):
    """生成指定设备的桌面入口，实际会话由 MeshCentral 校验。"""
    if principal.get("auth_type") != "jwt":
        raise HTTPException(403, "远程连接需要登录恩零管理后台")
    db = _db(request)
    with db.lock:
        device = catalog.get_device(db.conn, device_id)
    if not device or not device["enabled"]:
        raise HTTPException(404, "设备不存在或未启用")
    node = device["mesh_node_id"]
    if not node:
        raise HTTPException(409, "设备尚未绑定 MeshCentral 节点")
    base = os.getenv("TASKHUB_MESH_URL", "").strip()
    try:
        parts = urlsplit(base)
    except ValueError:
        raise HTTPException(503, "TASKHUB_MESH_URL 配置无效") from None
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise HTTPException(503, "请在 Server 配置有效的 TASKHUB_MESH_URL（HTTPS）")
    try:
        url = desktop_url(base, node, preview=preview)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(503, str(exc)) from None
    response.headers["Cache-Control"] = "no-store"
    return {"url": url}


@router.post("/devices", dependencies=[Depends(require_perm("device:write"))])
def admin_create_device(request: Request, body: AdminCreateDevice):
    db = _db(request)
    with db.lock:
        try:
            row = catalog.create_device(
                db.conn,
                device_id=body.device_id,
                display_name=body.display_name,
                max_concurrency=body.max_concurrency or 3,
                ip_address=body.ip_address or "",
                mesh_node_id=body.mesh_node_id or "",
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.put("/devices/{device_id}", dependencies=[Depends(require_perm("device:write"))])
def admin_update_device(
    request: Request, device_id: str, body: AdminUpdateDevice
):
    db = _db(request)
    with db.lock:
        row = catalog.update_device(
            db.conn,
            device_id,
            display_name=body.display_name,
            max_concurrency=body.max_concurrency,
            ip_address=body.ip_address,
            mesh_node_id=body.mesh_node_id,
            note=body.note,
            enabled=body.enabled,
        )
        if not row:
            raise HTTPException(404, "device not found")
        db.conn.commit()
    return row


@router.delete(
    "/devices/{device_id}",
    dependencies=[Depends(require_perm("device:write"))],
)
def admin_delete_device(request: Request, device_id: str):
    db = _db(request)
    with db.lock:
        ok = catalog.delete_device(db.conn, device_id)
        if not ok:
            raise HTTPException(404, "device not found")
        db.conn.commit()
    return {"ok": True, "device_id": device_id}


def _channel_directory(conn):
    """合并内置渠道、独立登记的渠道和旧店铺，目录只返回名称及平台，不读取账号。"""
    platforms = {name: target[1] for name, target in LEGACY_CHANNEL_JOBS.items()}
    platforms["快手"] = "kwaixiaodian"
    saved = settings.get_setting(conn, "shop_channels") or {}
    for name, platform in saved.items():
        platforms.setdefault(name, platform)
    # 历史店铺可能误留默认平台，多个平台有冲突时要求新店自行填写。
    previous = {}
    for row in conn.execute("SELECT DISTINCT channel, platform FROM shops").fetchall():
        name = row["channel"].strip()
        if name:
            previous.setdefault(name, set()).add(row["platform"].strip())
    for name, values in previous.items():
        platforms.setdefault(name, next(iter(values)) if len(values) == 1 else "")
    return platforms


@router.get("/channels", dependencies=[Depends(require_any_perm("shop:read", "product:read", "shop:write"))])
def admin_list_channels(request: Request):
    db = _db(request)
    with db.lock:
        return {"items": [{"name": name, "platform": platform, "publish_job": LEGACY_CHANNEL_JOBS.get(name, ("",))[0]}
                          for name, platform in _channel_directory(db.conn).items()]}


@router.post("/channels", dependencies=[Depends(require_perm("shop:write"))])
def admin_create_channel(request: Request, body: AdminCreateChannel):
    name, platform = body.name.strip(), body.platform.strip()
    if not name or not name.isprintable() or not platform.isprintable():
        raise HTTPException(400, "请填写有效渠道名称，名称和平台不能包含控制字符")
    db = _db(request)
    # 沿用全站配置表，独立于店铺生命周期。写锁覆盖查重和保存，避免并发新增互相覆盖。
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if name.casefold() in {item.casefold() for item in _channel_directory(conn)}:
            raise HTTPException(409, "渠道已存在，请直接选择")
        saved = settings.get_setting(conn, "shop_channels") or {}
        saved[name] = platform
        settings.set_setting(conn, "shop_channels", saved)
    return {"name": name, "platform": platform, "publish_job": ""}


@router.get("/shops", dependencies=[Depends(require_perm("shop:read"))])
def admin_list_shops(request: Request, enabled_only: bool = Query(False)):
    db = _db(request)
    with db.lock:
        return {"items": catalog.list_shops(db.conn, enabled_only=bool(enabled_only))}


@router.post("/shops", dependencies=[Depends(require_perm("shop:write"))])
def admin_create_shop(request: Request, body: AdminCreateShop):
    db = _db(request)
    with db.lock:
        try:
            row = catalog.create_shop(
                db.conn,
                name=body.name,
                shop_key=body.shop_key,
                channel=body.channel,
                platform=body.platform.strip() or _channel_directory(db.conn).get(body.channel.strip(), ""),
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.put("/shops/{shop_key}", dependencies=[Depends(require_perm("shop:write"))])
def admin_update_shop(request: Request, shop_key: str, body: AdminUpdateShop):
    db = _db(request)
    with db.lock:
        try:
            row = catalog.update_shop(
                db.conn,
                shop_key,
                name=body.name,
                channel=body.channel,
                platform=body.platform,
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            # 与新增接口一致，让表单展示渠道重名等可修正的输入错误。
            raise HTTPException(400, str(exc)) from exc
        if not row:
            raise HTTPException(404, "shop not found")
        db.conn.commit()
    return row


@router.delete(
    "/shops/{shop_key}",
    dependencies=[Depends(require_perm("shop:write"))],
)
def admin_delete_shop(request: Request, shop_key: str):
    db = _db(request)
    with db.lock:
        ok = catalog.delete_shop(db.conn, shop_key)
        if not ok:
            raise HTTPException(404, "shop not found")
        db.conn.commit()
    return {"ok": True, "shop_key": shop_key}


@router.post(
    "/shops/{shop_key}/accounts",
    dependencies=[Depends(require_perm("shop:write"))],
)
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
                phone=body.phone,
                login_id=body.login_id,
                password=body.password,
                login_device_ids=body.login_device_ids,
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        db.conn.commit()
    return row


@router.put(
    "/shop-accounts/{account_id}",
    dependencies=[Depends(require_perm("shop:write"))],
)
def admin_update_account(
    request: Request, account_id: int, body: AdminUpdateAccount
):
    db = _db(request)
    with db.lock:
        try:
            row = catalog.update_account(
                db.conn,
                account_id,
                account_name=body.account_name,
                phone=body.phone,
                login_id=body.login_id,
                password=body.password,
                login_device_ids=body.login_device_ids,
                note=body.note,
                enabled=body.enabled,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not row:
            raise HTTPException(404, "account not found")
        db.conn.commit()
    return row


@router.delete(
    "/shop-accounts/{account_id}",
    dependencies=[Depends(require_perm("shop:write"))],
)
def admin_delete_account(request: Request, account_id: int):
    db = _db(request)
    with db.lock:
        ok = catalog.delete_account(db.conn, account_id)
        if not ok:
            raise HTTPException(404, "account not found")
        db.conn.commit()
    return {"ok": True, "id": account_id}

def _legacy_product_url():
    """总览和渠道列表按相同规则识别来源，环境变量显式留空时使用本地队列。"""
    if "TASKHUB_LEGACY_BASE_URL" in os.environ:
        return os.environ["TASKHUB_LEGACY_BASE_URL"].strip()
    config = dotenv_values(Path(__file__).resolve().parents[3] / ".env")
    return (config.get("TASKHUB_LEGACY_BASE_URL") or "").strip()


def _legacy_product_client():
    """读取旧网关专用配置，凭据只用于服务端查询。"""
    legacy_url = _legacy_product_url()
    if not legacy_url:
        return None
    config = dotenv_values(Path(__file__).resolve().parents[3] / ".env")
    token = os.getenv("TASKHUB_LEGACY_TOKEN", config.get("TASKHUB_LEGACY_TOKEN") or "").strip()
    if not token:
        raise HTTPException(503, "未配置旧队列网关口令，请设置 TASKHUB_LEGACY_TOKEN；Docker 部署也可沿用 GATEWAY_TOKEN")
    try:
        return TaskHubClient(base_url=legacy_url, token=token, default_timeout=10)
    except TaskHubError as exc:
        raise HTTPException(502, "旧队列网关配置无效") from exc


def _list_legacy_products(legacy, channel, shop, status, limit):
    """复用只读查询，空筛选由客户端省略。"""
    try:
        return legacy.list_statuses(channel or "", shop or "", status=status, limit=limit)
    except (TaskHubError, ValueError) as exc:
        raise HTTPException(502, "旧队列查询失败，请检查网关连通性和口令") from exc


# 旧渠道队列的 channel（中文渠道名）→ 新网关的应用名 + 准备平台。
#
# 旧网关的队列是「渠道 + 店铺 + 链接」混排，新网关按渠道拆成独立应用，
# 所以复制时必须先按渠道找到对应的上架应用，再走「飞书准备 → 上架」两段。
# 表里没有的渠道不静默丢弃，统一计入返回体的 ``unsupported``。
LEGACY_CHANNEL_JOBS: dict[str, tuple[str, str]] = {
    "抖音": ("doudian_publish", "doudian"),
    "拼多多": ("pdd_publish", "pdd"),
    "天猫": ("tmall_publish", "tmall"),
}

# 允许勾选「飞书上架数据准备」的下游上架应用 → prepare platform。
PREPARE_FEISHU_JOBS: dict[str, str] = {
    "doudian_publish": "doudian",
    "pdd_publish": "pdd",
    "tmall_publish": "tmall",
}


def _channel_publish_target(channel: str) -> tuple[str, str] | None:
    """渠道中文名 → (上架 job, prepare platform)；未登记返回 None。"""
    return LEGACY_CHANNEL_JOBS.get(str(channel or "").strip())


def _merge_publish_payload(
    app: dict,
    *,
    shop: str,
    record_id: str,
    channel: str,
    source: dict,
    shop_info: dict | None = None,
    account_name: str | None = None,
    business: dict | None = None,
    legacy_source_id: str | None = None,
) -> dict:
    """下游上架 payload：应用默认参数 + 渠道引用字段（对齐管理端「飞书准备」创建）。

    去掉默认里的空 ``task_params`` 模板，避免盖住准备节点产出的 ``task_param``。
    """
    payload = dict(app.get("default_payload") or {})
    payload.pop("task_params", None)
    payload.pop("task_param", None)
    payload.update(
        {
            "mode": "once",
            "shop": shop,
            "record_id": record_id,
            "channel_task": source,
            "shop_info": shop_info or {
                "name": shop,
                "channel": channel,
            },
            "account_name": account_name or None,
        }
    )
    if legacy_source_id:
        payload["legacy_source_id"] = legacy_source_id
        payload["source_task_id"] = legacy_source_id
    if channel == "拼多多":
        # 渠道任务的账号来自对应店铺，本机再将它解析为已有 Session 别名。
        payload.pop("session_account", None)
        payload.pop("session_path", None)
        payload["account"] = account_name or None
    if isinstance(business, dict) and business:
        # 旧队列偶发自带业务对象；完整参数仍以飞书准备结果为准。
        payload["task_param"] = business
    return payload


def _create_prepare_then_publish(
    conn,
    *,
    app: dict,
    platform: str,
    payload: dict,
    shop_key: str = "",
    account_name: str = "",
    priority: int = 0,
):
    """创建 ``feishu_prepare_product``，并把上架应用挂进 ``_downstream_config``。

    抖音 / 拼多多 / 天猫共用：准备成功后 ack 再建下游上架任务。
    """
    return create_feishu_preparation(
        conn,
        platform=platform,
        job=app["job_name"],
        payload=payload,
        env_packages=list(app.get("env_packages") or [platform]),
        shop_key=shop_key or "",
        account_name=account_name or "",
        # 渠道复制和导入都没有手选设备。仅传账号，让准备和上架各自在领取时读取绑定。
        assign_device=False,
        priority=priority,
    )


@router.get("/product-tasks", dependencies=[Depends(require_perm("product:read"))])
def admin_list_product(
    request: Request,
    channel: str | None = None,
    shop: str | None = None,
    status: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
):
    legacy = _legacy_product_client()
    if legacy:
        items = _list_legacy_products(legacy, channel, shop, status, limit)
        return {"items": items, "source": "legacy"}
    db = _db(request)
    with db.lock:
        items = store.list_product_tasks(
            db.conn, channel=channel, shop=shop, status=status, limit=limit,
        )
    return {"items": items, "source": "local"}


@router.post(
    "/product-tasks/copy-legacy",
    dependencies=[Depends(require_perm("product:read")), Depends(require_perm("dispatch:write"))],
)
def admin_copy_legacy_product(request: Request, body: AdminCopyLegacyProduct):
    """按渠道复制选中的旧任务：抖音 / 拼多多 / 天猫均走「飞书准备 → 下游上架」。"""
    legacy = _legacy_product_client()
    if not legacy:
        raise HTTPException(503, "尚未配置旧队列网关")
    task_ids = set(body.task_ids)
    items = _list_legacy_products(legacy, body.channel, body.shop, body.status, 200)
    db = _db(request)
    copied = []
    unsupported = 0
    # 同一写事务内查来源并创建副本，防止重试或并发点击重复入队。
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        app_cache: dict[str, dict | None] = {}
        registered_shops = catalog.list_shops(conn, include_account_password=True)
        for item in items:
            source_id = item.get("task_id")
            if source_id not in task_ids:
                continue
            channel = str(item.get("channel") or "").strip()
            target = _channel_publish_target(channel)
            record_id = str(item.get("record_id") or "").strip()
            shop = str(item.get("shop") or "").strip()
            if not source_id or not channel or not shop:
                continue
            if not target:
                unsupported += 1
                # 仍落一条暂停副本，便于在任务管理里看到「渠道未支持」。
                paused = store.create_dispatch_task(
                    conn,
                    job="legacy_channel_copy",
                    payload={
                        "shop": shop,
                        "record_id": record_id,
                        "legacy_source_id": source_id,
                        "channel_task": {
                            "task_id": source_id,
                            "record_id": record_id,
                            "link_no": item.get("link_no") or "",
                            "channel": channel,
                            "shop": shop,
                        },
                        "copy_note": f"渠道「{channel}」尚未配置上架应用",
                    },
                )
                copied.append(store.pause_dispatch(conn, paused["task_id"]))
                continue
            job_name, platform = target
            if job_name not in app_cache:
                app_cache[job_name] = store.get_app_by_job(conn, job_name)
            app = app_cache.get(job_name)
            already_copied = conn.execute(
                # 三个条件分别对应：上游上架任务本身、历史 downstream 配置、
                # 以及现在的飞书准备任务（legacy_source_id 存在 _downstream_config 里）。
                """SELECT 1 FROM dispatch_tasks
                   WHERE json_extract(payload_json, '$.legacy_source_id') = ?
                      OR (job = ? AND json_extract(payload_json, '$.downstream.payload.legacy_source_id') = ?)
                      OR (job = ? AND json_extract(payload_json, '$._downstream_config.task.payload.legacy_source_id') = ?)
                   LIMIT 1""",
                (source_id, FEISHU_PREP_JOB, source_id, PREPARE_PRODUCT_JOB, source_id),
            ).fetchone()
            if already_copied:
                continue
            source = {
                "task_id": source_id,
                "record_id": record_id,
                "link_no": item.get("link_no") or "",
                "channel": channel,
                "shop": shop,
            }
            registered = store._match_channel_shop(registered_shops, shop, channel)
            accounts = registered["accounts"] if registered else []
            enabled_accounts = [
                account for account in accounts if account["enabled"]
            ]
            # 仅固定唯一启用的账号，账号的登录设备可能在排队期间更换。
            account = (
                enabled_accounts[0]
                if registered
                and registered["enabled"]
                and len(enabled_accounts) == 1
                else None
            )
            account_name = account["account_name"] if account else ""
            shop_info = {
                "shop_key": registered["shop_key"] if registered else None,
                "name": shop,
                "channel": channel,
                "platform": registered["platform"] if registered else platform,
                "accounts": [
                    {
                        key: acc[key]
                        for key in (
                            "account_name",
                            "login_id",
                            "phone",
                            "password",
                            "enabled",
                            "login_device_ids",
                        )
                        if key in acc
                    }
                    for acc in accounts
                ],
            }
            business = next(
                (
                    item[key]
                    for key in ("task_param", "task_params", "payload")
                    if isinstance(item.get(key), dict)
                ),
                None,
            )
            # 副本必须有关联账号，避免准备成功后才在 Worker 登录时报错。
            missing_login_account = platform in {"doudian", "tmall", "pdd"} and not (
                registered and registered["enabled"] and enabled_accounts
            )
            runnable = bool(app and app.get("enabled") and record_id and not missing_login_account)
            if runnable:
                payload = _merge_publish_payload(
                    app,
                    shop=shop,
                    record_id=record_id,
                    channel=channel,
                    source=source,
                    shop_info=shop_info,
                    account_name=account_name or None,
                    business=business,
                    legacy_source_id=source_id,
                )
                task = _create_prepare_then_publish(
                    conn,
                    app=app,
                    platform=platform,
                    payload=payload,
                    shop_key=(
                        registered["shop_key"]
                        if registered and registered["enabled"]
                        else ""
                    ),
                    account_name=account_name,
                )
            else:
                payload = {
                    "mode": "once",
                    "shop": shop,
                    "record_id": record_id,
                    "legacy_source_id": source_id,
                    "channel_task": source,
                    "shop_info": shop_info,
                    "account_name": account_name or None,
                    "copy_note": (
                        f"请先在「应用」中启用 {job_name or channel}"
                        if not app or not app.get("enabled")
                        else "缺少飞书记录 ID" if not record_id
                        else f"未找到与「{shop}」匹配的已启用{channel}店铺及登录账号，请核对店铺名称后重新复制"
                    ),
                }
                if isinstance(business, dict) and business:
                    payload["task_param"] = business
                task = store.create_dispatch_task(
                    conn,
                    job="legacy_channel_copy",
                    payload=payload,
                )
                task = store.pause_dispatch(conn, task["task_id"])
            copied.append(task)
    for task in copied:
        publish_task_event(kind="task_created", task=task)
    return {
        "imported": len(copied),
        "skipped": max(0, len(task_ids) - len(copied)),
        "unsupported": unsupported,
    }


@router.post("/product-tasks", dependencies=[Depends(require_perm("product:write"))])
def admin_create_product(request: Request, body: AdminCreateProduct):
    db = _db(request)
    with db.lock:
        row = store.create_product_task(
            db.conn,
            channel=body.channel,
            shop=body.shop,
            link_no=body.link_no,
            record_id=body.record_id,
            extra=body.extra,
        )
        db.conn.commit()
    if row.get("status") == STATUS_QUEUED:
        get_event_hub().publish({"type": "queue_changed"})
    return row


@router.post(
    "/product-tasks/import",
    dependencies=[Depends(require_perm("product:write")), Depends(require_perm("dispatch:write"))],
)
def admin_import_product(request: Request, body: AdminImportProduct):
    """导入本地商品队列：按渠道走「飞书准备 → 下游上架」（抖音 / 拼多多 / 天猫）。"""
    channel, shop = body.channel.strip(), body.shop.strip()
    task_ids = list(dict.fromkeys(body.task_ids or []))
    if task_ids and (channel or shop):
        raise HTTPException(400, "请按任务选择或按渠道和店铺导入")
    if not task_ids and (not channel or not shop):
        raise HTTPException(400, "请填写渠道和店铺")
    db = _db(request)
    imported = []
    skipped = 0
    unsupported = 0
    # 新连接隔离请求事务；先取得 SQLite 写锁，再读来源，避免重复点击导入同一批。
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        app_cache: dict[str, dict | None] = {}
        registered_shops = catalog.list_shops(conn, include_account_password=True)
        if task_ids:
            # SQLite 占位符按选择数生成，任务 ID 始终作为绑定参数传入。
            placeholders = ", ".join("?" for _ in task_ids)
            items = conn.execute(
                f"""SELECT task_id, record_id, link_no, channel, shop FROM product_tasks
                    WHERE task_id IN ({placeholders}) AND status IN (?, ?) ORDER BY id""",
                (*task_ids, STATUS_QUEUED, STATUS_FAIL),
            ).fetchall()
            skipped = len(task_ids) - len(items)
        else:
            items = conn.execute(
                """SELECT task_id, record_id, link_no, channel, shop FROM product_tasks
                   WHERE channel = ? AND shop = ? AND status = ? ORDER BY id""",
                (channel, shop, STATUS_QUEUED),
            ).fetchall()
        for item in items:
            record_id = (item["record_id"] or "").strip()
            item_channel = str(item["channel"] or "").strip()
            item_shop = str(item["shop"] or "").strip()
            if not record_id:
                skipped += 1
                continue
            target = _channel_publish_target(item_channel)
            if not target:
                unsupported += 1
                skipped += 1
                continue
            job_name, platform = target
            if job_name not in app_cache:
                app_cache[job_name] = store.get_app_by_job(conn, job_name)
            app = app_cache.get(job_name)
            if not app or not app.get("enabled"):
                raise HTTPException(
                    400,
                    f"请先在「应用」中添加并启用 {job_name}（渠道：{item_channel}）",
                )
            source = {
                "task_id": item["task_id"],
                "record_id": record_id,
                "link_no": item["link_no"] or "",
                "channel": item_channel,
                "shop": item_shop,
            }
            registered = store._match_channel_shop(registered_shops, item_shop, item_channel)
            accounts = registered["accounts"] if registered else []
            enabled_accounts = [
                account for account in accounts if account["enabled"]
            ]
            if platform == "pdd" and not (registered and registered["enabled"] and enabled_accounts):
                # 保留原队列记录，待补齐账号再导入。
                skipped += 1
                continue
            account = (
                enabled_accounts[0]
                if registered
                and registered["enabled"]
                and len(enabled_accounts) == 1
                else None
            )
            account_name = account["account_name"] if account else ""
            shop_info = {
                "shop_key": registered["shop_key"] if registered else None,
                "name": item_shop,
                "channel": item_channel,
                "platform": registered["platform"] if registered else platform,
                "accounts": [
                    {
                        key: acc[key]
                        for key in (
                            "account_name",
                            "login_id",
                            "phone",
                            "password",
                            "enabled",
                            "login_device_ids",
                        )
                        if key in acc
                    }
                    for acc in accounts
                ],
            }
            payload = _merge_publish_payload(
                app,
                shop=item_shop,
                record_id=record_id,
                channel=item_channel,
                source=source,
                shop_info=shop_info,
                account_name=account_name or None,
                legacy_source_id=item["task_id"],
            )
            task = _create_prepare_then_publish(
                conn,
                app=app,
                platform=platform,
                payload=payload,
                shop_key=(
                    registered["shop_key"]
                    if registered and registered["enabled"]
                    else ""
                ),
                account_name=account_name,
            )
            # 在同一事务标记来源，创建失败时两边一并回滚。
            conn.execute(
                """UPDATE product_tasks SET status = ?, note = ?, updated_at = ?
                   WHERE task_id = ?""",
                (STATUS_IMPORTED, task["task_id"], task["updated_at"], item["task_id"]),
            )
            imported.append(task)
    for task in imported:
        publish_task_event(kind="task_created", task=task)
    return {
        "imported": len(imported),
        "skipped": skipped,
        "unsupported": unsupported,
    }


@router.post(
    "/product-tasks/{task_id}/cancel",
    dependencies=[Depends(require_perm("product:write"))],
)
def admin_cancel_product(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        _guard_update_running_tasks(db.conn, [task_id])
        row = store.cancel_product(db.conn, task_id)
        db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    return row


@router.post(
    "/product-tasks/{task_id}/requeue",
    dependencies=[Depends(require_perm("product:write"))],
)
def admin_requeue_product(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        _guard_update_running_tasks(db.conn, [task_id])
        row = store.requeue_product_by_id(db.conn, task_id)
        db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    if row.get("status") == STATUS_QUEUED:
        get_event_hub().publish({"type": "queue_changed"})
    return row


@router.get("/dispatch-tasks", dependencies=[Depends(require_perm("dispatch:read"))])
def admin_list_dispatch(
    request: Request,
    response: Response,
    grouped: bool = False,
    workflow: str | None = None,
    # FastAPI 通过 Query 读取同名参数，旧版单值 URL 仍按一个选项处理。
    device_id: list[str] | None = Query(None),
    status: list[str] | None = Query(None),
    job: list[str] | None = Query(None),
    q: str | None = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    db = _db(request)
    with db.lock:
        items, total = store.list_dispatch_tasks(
            db.conn, grouped=grouped, workflow=workflow,
            device_id=device_id,
            status=status,
            job=job,
            q=q,
            limit=limit,
            offset=offset,
        )
    response.headers["Cache-Control"] = "no-store"
    request.state.dispatch_list_count = len(items)
    return {"items": items, "total": total, "has_more": offset + (limit if grouped else len(items)) < total}


def _resolve_dispatch_shop(conn, body: AdminCreateDispatch, payload: dict) -> str:
    """在创建准备任务之前确定唯一店铺，避免父子任务各自按裸店名选到不同渠道。"""
    key = body.shop_key.strip()
    publish = body.job in PREPARE_FEISHU_JOBS
    # 非上架应用的业务参数也可能叫 channel、shop；只有顶层显式选店或账号才解析它们。
    if not publish and not (body.channel or body.shop or body.shop_name or key or body.account_name):
        return key

    # 不从应用默认参数推断店铺，默认 task_params 可能只是一份示例商品模板。
    sources = [body.payload]
    if publish:
        for field in ("task_param", "channel_task"):
            source = body.payload.get(field)
            if isinstance(source, dict):
                sources.append(source)
        legacy = body.payload.get("task_params")
        if isinstance(legacy, dict) and not (key or body.shop or body.shop_name):
            sources.append(legacy)

    def unique(label, fields, *values):
        supplied = [*values, *(src.get(k) for src in sources for k in fields)]
        choices = {v.strip() for v in supplied if isinstance(v, str) and v.strip()}
        if len(choices) > 1:
            raise ValueError(f"请求中的{label}不一致，请核对顶层字段和 payload")
        return next(iter(choices), "")

    channel = unique("渠道", ("channel", "销售渠道"), body.channel)
    name = unique("店铺名称", ("shop", "shop_name", "销售店铺"), body.shop, body.shop_name)
    # 仅传编号时也核对上架渠道，避免自建渠道店铺的账号被发送到其他平台。
    if publish and key and not channel:
        registered = catalog.get_shop_by_key(conn, key)
        if registered and registered["channel"]:
            target = _channel_publish_target(registered["channel"])
            if not target or target[0] != body.job:
                raise ValueError("店铺渠道与上架应用不匹配")
    if not channel or not (name or key):
        if body.channel.strip() or body.shop.strip() or body.shop_name.strip():
            raise ValueError("按店名选店时请同时填写渠道和店铺名称")
        return key

    target = _channel_publish_target(channel)
    if publish and (not target or target[0] != body.job):
        raise ValueError(f"渠道与上架应用不匹配: {channel} / {body.job}")
    # 旧工作流有时只把店名放在 shop_key。若它是本渠道的正式编号则沿用，
    # 否则只允许将裸店名按渠道重新匹配，不把其他店的自定义编号解释成店名。
    if not name:
        registered = catalog.get_shop_by_key(conn, key, with_accounts=False)
        if registered and registered["channel"] == channel:
            name = registered["name"]
        elif registered and registered["name"] != key:
            raise ValueError(f"shop_key 与渠道不一致: {channel} / {key}")
        else:
            name = key
    # 复用渠道导入的精确匹配和历史后缀规则，查目录时不加载所有店铺的账号。
    shop = store._match_channel_shop(catalog.list_shops(conn, with_accounts=False), name, channel)
    if not shop:
        raise ValueError(f"店铺不存在或匹配不唯一: {channel} / {name}")
    if not shop["enabled"]:
        raise ValueError(f"店铺未启用: {channel} / {name}")
    if key and key not in (name, shop["shop_key"]):
        raise ValueError(f"shop_key 与渠道、店铺名称不一致: {channel} / {name}")
    # Worker 优先读取 shop_info；丢弃复制来的旧快照，由创建逻辑按本店账号重新注入。
    payload.pop("shop_info", None)
    payload.update(channel=channel, shop=name, shop_key=shop["shop_key"])
    if publish:
        # 创建逻辑用 setdefault 补账号，不能让旧 payload 覆盖已校验的登录身份。
        account = unique("账号", (), body.account_name, body.payload.get("account_name"), body.payload.get("子账号"))
        for field in ("account_name", "子账号"):
            payload.pop(field, None)
        if account:
            payload["account_name"] = account
    return shop["shop_key"]


def _reuse_link_split(conn, payload):
    """在创建接口已有的写事务中按飞书模板查重，保留原任务编号和历次执行记录。"""
    rid = str(payload.get("record_id") or payload.get("记录id") or "").strip()
    if not rid or (payload.get("记录id") and str(payload["记录id"]).strip() != rid):
        raise ValueError("请提供唯一的飞书模板记录 ID")
    # 飞书记录 ID 区分大小写。MySQL 默认排序规则可能忽略大小写，需显式按字节比较。
    def field(name):
        path = f"""json_extract(payload_json, '$."{name}"')"""
        if getattr(conn, "dialect", "") == "mysql":
            # 在 NULLIF 之前转换，避免生产库连接与 JSON 字段的排序规则不同而报 1267。
            return f"CAST(JSON_UNQUOTE({path}) AS BINARY)"
        return path

    key = f"TRIM(COALESCE(NULLIF({field('record_id')}, ''), {field('记录id')}))"
    # 旧数据中可能有多条同模板任务。优先保护正在运行的任务，其次看最新一次触发，
    # 防止更早的失败记录覆盖后续成功。定时计划、组合任务和人工取消的任务不自动重启。
    previous = conn.execute(f"""
        SELECT task_id,status,error FROM dispatch_tasks
        WHERE job='feishu_link_split' AND schedule_type='immediate' AND {key}=?
          AND json_extract(payload_json, '$._downstream_config') IS NULL
          AND json_extract(payload_json, '$.upstream_task_id') IS NULL
        ORDER BY CASE WHEN status=? THEN 0 WHEN status IN (?, '等待重试') THEN 1 ELSE 2 END, id DESC
        LIMIT 1
    """, (rid, STATUS_RUNNING, STATUS_QUEUED)).fetchone()
    if not previous:
        return None
    tid = previous["task_id"]
    if previous["status"] in (STATUS_RUNNING, STATUS_QUEUED, "等待重试"):
        return dict(store.get_dispatch_by_id(conn, tid), deduplicated=True)
    if previous["status"] == STATUS_FAIL and previous["error"] not in ("cancelled", "cancel_requested"):
        row = store.requeue_dispatch_by_id(conn, tid)
        if not row or row["status"] != STATUS_QUEUED:
            raise ValueError("该模板原任务无法重新排队，请核对任务依赖")
        return dict(row, retried=True)
    return None


@router.post("/dispatch/workflows", dependencies=[Depends(require_perm("dispatch:write"))])
def _create_workflow(request: Request, body: WorkflowPlan):
    """把静态插件依赖图一次性写进原调度队列，不另建执行器或轮询进程。"""
    # 复用设备近期安装回执，不能只凭前端选择器判断插件已经就绪。
    from .plugins import ready, _check_template

    name = body.name.strip()
    if not name:
        raise HTTPException(400, "请填写工作流名称")
    installed = ready()
    if body.template:
        _check_template(body, installed)
    db = _db(request)
    rows = []
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for number, step in enumerate(body.steps, 1):
            app = store.get_app_by_job(conn, step.job)
            if not app or not app["enabled"]:
                raise HTTPException(400, f"步骤 {number} 的应用未启用")
            if len(set(step.after)) != len(step.after) or any(n < 1 or n >= number for n in step.after):
                raise HTTPException(400, f"步骤 {number} 只能依赖不重复的在前步骤")
            version = step.payload.get("_plugin_version")
            if not any(r["id"] == step.job and r["version"] == version and
                       (not step.device or step.device == r["device"]) for r in installed):
                raise HTTPException(409, f"步骤 {number} 没有匹配该版本的执行设备")
            # 控制字段由服务端生成，禁止通过业务参数嵌套旧的裂变或下游协议。
            if any((k.startswith("_") and k != "_plugin_version") or k in
                   {"fanout", "downstream_task_id", "downstream_task_ids", "upstream_task_id", "channel_task"}
                   for k in step.payload):
                raise HTTPException(400, f"步骤 {number} 包含调度保留字段")
            parents = [rows[n-1]["task_id"] for n in step.after]
            params = dict(step.payload, _dag={"number": number, "after": step.after, "parents": parents})
            if body.template:
                # 保留不可变的模板引用，发布新版时不改变历史任务的依赖关系。
                params["_dag"]["template"] = body.template
            if parents:
                params["_waiting"] = True
            row = store.create_dispatch_task(conn, job=step.job, payload=params, device_id=step.device,
                                             env_packages=app["env_packages"], _derived=True)
            tid = row["task_id"]
            if not rows:
                store._start_workflow(conn, tid, step.job, {"_workflow_name": name})
                wid = conn.execute("SELECT workflow_id FROM workflow_members WHERE task_id=?", (tid,)).fetchone()["workflow_id"]
            else:
                # 旧列表用第一个上游定位，完整汇合条件则由 _dag.parents 保存。
                conn.execute("INSERT INTO workflow_members VALUES (?,?,?,?,?)",
                             (tid, "", wid, name, parents[0] if parents else ""))
            if parents:
                conn.execute("UPDATE dispatch_tasks SET status=? WHERE task_id=?", (store.STATUS_WAIT_UPSTREAM, tid))
                row["status"] = store.STATUS_WAIT_UPSTREAM
            rows.append(row)
    for row in rows:
        publish_task_event(kind="task_created", task=row)
    return {"workflow_id": wid, "task_ids": [r["task_id"] for r in rows]}


@router.post("/dispatch-tasks", dependencies=[Depends(require_perm("dispatch:write"))])
def admin_create_dispatch(request: Request, body: AdminCreateDispatch):
    return _create_dispatch(request, body)


def _split_parent_and_receipt(conn, split, ref):
    """在同一写锁内核验租约、查重和入队，避免两个并发请求各创建一次。"""
    parent = conn.execute("SELECT * FROM dispatch_tasks WHERE task_id=?", (split.task_id,)).fetchone()
    latest = conn.execute(f"SELECT id FROM dispatch_log_runs WHERE task_id=? ORDER BY {task_logs.LATEST_RUN_ORDER} LIMIT 1",
                          (split.task_id,)).fetchone()
    now = store._now()
    if (not parent or parent["job"] != "feishu_link_split" or parent["status"] != STATUS_RUNNING
            or not latest or latest["id"] != split.run_id or (parent["leased_until"] or "") <= now
            or parent["error"] in ("cancel_requested", "restart_requested")
            or (parent["expires_at"] and parent["expires_at"] <= now)):
        raise HTTPException(409, "裂变任务租约已失效")
    # 兼容旧 Worker 的回执。只按准备任务的 source 精确匹配，避免误认上架任务。
    field = "json_extract(payload_json, '$.source.record_id')"
    if getattr(conn, "dialect", "") == "mysql":
        field = f"CAST(JSON_UNQUOTE({field}) AS BINARY)"
    hits = conn.execute(f"SELECT task_id,payload_json FROM dispatch_tasks WHERE job=? AND {field}=? LIMIT 2",
                        (PREPARE_PRODUCT_JOB, split.record_id)).fetchall()
    if hits:
        source = json.loads(hits[0]["payload_json"])["source"]
        if len(hits) != 1 or any(source.get(k) != v for k, v in ref.items()):
            raise HTTPException(409, "裂变明细已有冲突任务，请核对队列")
        return parent, hits[0]["task_id"], latest
    if split.lookup_only:
        raise HTTPException(409, "派发回执未知，请核对队列 " + split.link_no)
    return parent, None, latest


def _create_dispatch(request, body, *, split=None):
    db = _db(request)
    if body.job in (FEISHU_PREP_JOB, PREPARE_PRODUCT_JOB):
        raise HTTPException(400, "飞书上架数据准备需要配置下游，请在上游应用中选择")
    if body.upstream and body.prepare_feishu:
        raise HTTPException(400, "只能选择一个上游任务")
    if body.prepare_feishu and body.job not in PREPARE_FEISHU_JOBS:
        raise HTTPException(
            400,
            "飞书上架数据准备仅支持：" + "、".join(sorted(PREPARE_FEISHU_JOBS)),
        )
    recurring = body.schedule_type.strip().lower() in ("cron", "crontab")
    with db.lock, db.session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if split:
            parent, existing, latest = _split_parent_and_receipt(conn, split, body.payload)
            if existing:
                return {"task_id": existing, "deduplicated": True}
        app = store.get_app_by_job(conn, body.job)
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
        for key in ("_downstream_config", "downstream_task_id", "upstream_task_id"):
            payload.pop(key, None)
        try:
            shop_key = _resolve_dispatch_shop(conn, body, payload)
            downstream = dict(
                job=body.job,
                payload=payload,
                env_packages=pkgs,
                device_id=body.device_id,
                device_ids=body.device_ids,
                assign_device=body.assign_device,
                priority=body.priority,
                schedule_type=body.schedule_type,
                schedule_expr=body.schedule_expr,
                shop_key=shop_key,
                account_name=body.account_name,
                expires_at=body.expires_at or None,
                expire_in_sec=body.expire_in_sec,
                expire_preset=body.expire_preset or "never",
            )
            if body.upstream:
                upstream = body.upstream
                upstream_app = store.get_app_by_job(conn, upstream.job.strip())
                if (
                    not upstream_app
                    or not upstream_app.get("enabled")
                    or upstream.job.strip() in (FEISHU_PREP_JOB, PREPARE_PRODUCT_JOB)
                ):
                    raise ValueError("请选择已启用的 Scheduler 上游应用")
                if upstream.target_key in {"task_id", "upstream_task_id", "downstream_task_id", "run_device_id", "channel", "shop", "shop_key", "shop_info", "account_name", "source_task_id", "legacy_source_id", "channel_task", "prepared_upstream_task_id"}:
                    raise ValueError("输出只能写入业务参数，不能覆盖关联或路由字段")
                upstream_payload = dict(upstream.payload if upstream.payload is not None else upstream_app.get("default_payload") or {})
                # 配置由网关持有，Worker 执行时只收到上游自己的业务参数。
                upstream_payload["_downstream_config"] = {
                    "task": downstream, "result_key": upstream.result_key.strip(), "target_key": upstream.target_key,
                }
                upstream_schedule = {}
                if recurring:
                    # 周期配置属于上游。每次成功都生成一条立即执行的下游任务。
                    upstream_schedule = {
                        key: downstream[key] for key in (
                            "schedule_type", "schedule_expr", "expires_at", "expire_in_sec", "expire_preset",
                        )
                    }
                    downstream.update(schedule_type="immediate", schedule_expr="")
                row = store.create_dispatch_task(
                    conn, job=upstream.job.strip(), payload=upstream_payload,
                    **upstream_schedule,
                    device_ids=upstream.device_ids,
                    env_packages=upstream_app.get("env_packages") or [], priority=body.priority,
                )
            elif body.prepare_feishu:
                # platform 必须与下游上架应用对齐（天猫/拼多多/抖店），勿默认 doudian。
                row = create_feishu_preparation(
                    conn,
                    platform=PREPARE_FEISHU_JOBS[body.job],
                    **downstream,
                )
                if split:
                    store._link_workflow(conn, parent, row["task_id"], latest)
            else:
                row = None
                if body.job == "feishu_link_split" and body.schedule_type.strip().lower() == "immediate":
                    row = _reuse_link_split(conn, payload)
                if row is None:
                    row = store.create_dispatch_task(conn, **downstream)
            # 复用已有任务时保留原名称，避免重复提交改变其他人的工作流。
            name = body.workflow_name.strip()
            if name and not row.get("deduplicated") and not row.get("retried"):
                tid = row["task_id"]
                member = conn.execute("SELECT workflow_id FROM workflow_members WHERE task_id=? AND run_key=''", (tid,)).fetchone()
                if not member:
                    store._start_workflow(conn, tid, row["job"], {"_workflow_name": name})
                    member = conn.execute("SELECT workflow_id FROM workflow_members WHERE task_id=? AND run_key=''", (tid,)).fetchone()
                _rename_workflow(conn, member["workflow_id"], name)
                row.update(workflow_id=member["workflow_id"], workflow_name=name)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    if not row.get("deduplicated"):
        publish_task_event(kind="task_updated" if row.get("retried") else "task_created", task=row)
    return row


def _rename_workflow(conn, wid, name):
    # 工作流名称在每条成员记录中保存，整组更新才能让所有步骤同时命中搜索。
    root = conn.execute("""
        SELECT t.task_id,t.schedule_type,t.payload_json,w.run_key FROM workflow_members w
        JOIN dispatch_tasks t ON t.task_id=w.task_id WHERE w.workflow_id=? AND w.upstream_task_id=''
    """, (wid,)).fetchone()
    if not conn.execute("SELECT 1 FROM workflow_members WHERE workflow_id=?", (wid,)).fetchone():
        raise HTTPException(404, "工作流不存在")
    conn.execute("UPDATE workflow_members SET workflow_name=? WHERE workflow_id=?", (name, wid))
    # 尚未运行的计划需要保留后续轮次的名字，已执行的轮次只改本组。
    if root and root["schedule_type"] == "cron" and not root["run_key"]:
        payload = json.loads(root["payload_json"])
        payload["_workflow_name"] = name
        conn.execute("UPDATE dispatch_tasks SET payload_json=? WHERE task_id=?", (json.dumps(payload, ensure_ascii=False), root["task_id"]))


def _delete_workflows(conn, workflow_ids):
    """按完整组号删除。与任务领取使用同一把写锁，任一组状态变化则回滚整批。"""
    ids = list(dict.fromkeys(workflow_ids))
    if not ids or any(not wid.strip() for wid in ids):
        raise HTTPException(400, "请指定有效任务组")
    conn.execute("BEGIN IMMEDIATE")
    marks = ",".join("?" for _ in ids)
    members = conn.execute(f"""
        SELECT w.workflow_id, w.task_id, w.run_key, t.status, r.finished_at,
               EXISTS (SELECT 1 FROM workflow_members x WHERE x.task_id=w.task_id
                       AND x.workflow_id<>w.workflow_id) AS shared
        FROM workflow_members w JOIN dispatch_tasks t ON t.task_id=w.task_id
        LEFT JOIN dispatch_log_runs r ON r.id=w.run_key AND r.task_id=w.task_id
        WHERE w.workflow_id IN ({marks})
    """, tuple(ids)).fetchall()
    if {row["workflow_id"] for row in members} != set(ids):
        raise HTTPException(409, "任务组已变化，请刷新后重试")
    tasks = []
    for row in members:
        if row["run_key"]:
            # 定时计划的每轮共用 task_id。历史组只移除本轮关联，保留入口、日志和其他轮次。
            if row["finished_at"] is None:
                raise HTTPException(409, "定时轮次尚未结束或无法确认状态，未删除任何任务组")
            continue
        if row["shared"] or row["status"] in (STATUS_RUNNING, "取消中", "重启中"):
            raise HTTPException(409, "存在执行中或共享的任务，请等待任务结束后重试，未删除任何任务组")
        tasks.append(row["task_id"])
    _guard_update_running_tasks(conn, tasks)
    # 先移除本轮关系，普通任务和专属下游沿用单任务删除规则，运行日志由外键级联清理。
    conn.execute(f"DELETE FROM workflow_members WHERE workflow_id IN ({marks})", tuple(ids))
    for tid in tasks:
        if not store.delete_dispatch(conn, tid):
            raise HTTPException(409, "任务状态已变化，未删除任何任务组")
    return {"action": "delete", "ok_count": len(ids), "fail_count": 0,
            "workflow_ids": ids, "deleted_tasks": len(tasks)}


@router.post(
    "/dispatch-tasks/batch",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_batch_dispatch(request: Request, body: AdminBatchDispatch):
    db = _db(request)
    if body.workflow_ids or (body.workflow_id and body.action == "delete"):
        if body.action != "delete" or body.task_ids or (body.workflow_id and body.workflow_ids):
            raise HTTPException(400, "整组删除不能混传任务号或其他操作")
        with db.lock, db.session() as conn:
            result = _delete_workflows(conn, body.workflow_ids or [body.workflow_id])
        publish_task_event(kind="task_batch", extra={"action": "delete", "result": result})
        return result
    if body.action == "rename":
        name = body.workflow_name.strip()
        if not name or not body.workflow_id or body.task_ids:
            raise HTTPException(400, "请指定一个工作流并填写名称")
        with db.lock, db.session() as conn:
            conn.execute("BEGIN IMMEDIATE")
            _rename_workflow(conn, body.workflow_id, name)
        publish_task_event(kind="task_batch", extra={"action": "rename"})
        return {"workflow_id": body.workflow_id, "workflow_name": name}
    with db.lock, db.session() as conn:
        if body.workflow_id:
            # 与领取和回报串行核对，拒绝客户端传来的成员清单，避免重试时重复触发成功的分支。
            if body.action not in ("resume", "cancel") or body.task_ids:
                raise HTTPException(400, "任务组仅支持重试失败步骤或取消未完成步骤")
            conn.execute("BEGIN IMMEDIATE")
            members = conn.execute("""
                SELECT t.task_id, t.status, t.error, w.run_key FROM workflow_members w
                JOIN dispatch_tasks t ON t.task_id=w.task_id
                LEFT JOIN dispatch_log_runs r ON r.id=w.run_key AND r.task_id=t.task_id
                WHERE w.workflow_id=? AND (w.run_key='' OR (r.id IS NOT NULL AND r.finished_at IS NULL))
            """, (body.workflow_id,)).fetchall()
            if body.action == "resume":
                body.task_ids = [r["task_id"] for r in members
                                 if r["status"] == STATUS_FAIL and r["error"] != "cancelled" and not r["run_key"]]
            else:
                body.task_ids = [r["task_id"] for r in members if r["status"] in
                                 (STATUS_SCHEDULED, STATUS_RUNNING, STATUS_PAUSED, STATUS_QUEUED, "等待重试", "等待上游")
                                 and r["error"] != "cancel_requested"]
            if not body.task_ids:
                raise HTTPException(409, "该组已无可操作步骤，请刷新")
        _guard_update_running_tasks(conn, body.task_ids)
        if body.action.strip().lower() == "resume" and any(
            (store.get_dispatch_by_id(conn, task_id) or {}).get("job") == "legacy_channel_copy"
            for task_id in body.task_ids
        ):
            raise HTTPException(409, "选中的任务包含待配置的渠道副本，请查看任务参数中的暂停原因")
        try:
            result = store.batch_dispatch(
                conn, action=body.action, task_ids=body.task_ids
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if body.workflow_id and result["fail_count"]:
            raise HTTPException(409, "任务状态已变化，请刷新后重试")
    publish_task_event(
        kind="task_batch",
        extra={"action": body.action, "result": result},
    )
    return result


@router.put(
    "/dispatch-tasks/{task_id}/payload",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_update_dispatch_payload(request: Request, task_id: str, body: AdminUpdateDispatchPayload):
    """编辑尚可重跑的业务参数，保留路由与旧队列来源。"""
    db = _db(request)
    with db.lock, db.session() as conn:
        # 与领取使用同一事务锁，避免保存时任务已经被 Worker 取走。
        conn.execute("BEGIN IMMEDIATE")
        row = store.get_dispatch_by_id(conn, task_id)
        if not row:
            raise HTTPException(404, "任务不存在")
        if row["status"] not in (STATUS_QUEUED, STATUS_PAUSED, STATUS_SCHEDULED, STATUS_FAIL):
            raise HTTPException(409, "当前状态不能修改任务参数")
        if body.expected_updated_at and row["updated_at"] != body.expected_updated_at:
            raise HTTPException(409, "任务已更新，请重新打开参数窗口")

        current = row["payload"]
        if current.get("_dag") or "_dag" in body.payload:
            raise HTTPException(409, "工作流参数已锁定，请重新创建工作流")
        if current.get("_split") or current.get("_waiting"):
            raise HTTPException(409, "拆分参数由本轮入口生成，请重试原任务或重新发起采集")
        source = current.get("channel_task")
        editable = dict(body.payload)
        if row["job"] in (FEISHU_PREP_JOB, PREPARE_PRODUCT_JOB):
            # 允许修正查询来源；依赖关系与重试由网关 / Worker 维护。
            reference = editable.get("source")
            if not isinstance(reference, dict) or not str(reference.get("record_id") or "").strip():
                raise HTTPException(400, "飞书准备任务需要有效的 source.record_id")
            current["source"] = reference
        elif isinstance(source, dict):
            # 复制任务只替换业务对象。同步旧引用中的 record_id，兼容仍从它读取的 Worker。
            record_id = editable.get("record_id")
            if not isinstance(record_id, str) or not record_id.strip():
                raise HTTPException(400, "渠道任务参数需要有效的 record_id")
            editable["record_id"] = record_id.strip()
            current["task_param"] = editable
            if current.get("prepared_upstream_task_id"):
                if not editable.get("上架属性") or not editable.get("规格模板_list"):
                    raise HTTPException(400, "已准备的任务需要保留上架属性和规格")
                current.pop("task_params", None)
            current["record_id"] = editable["record_id"]
            source["record_id"] = editable["record_id"]
            if isinstance(editable.get("link_no"), str):
                source["link_no"] = current["link_no"] = editable["link_no"]
            current["run_device_id"] = row["device_ids"]
        else:
            # 普通编辑不允许从 JSON 注入或删除网关维护的关联配置。
            if row["job"] in store.COLLECTION_JOBS:
                # 任务编辑只改采集范围和同步选项，身份与父子关系由调度器控制。
                for key in ("shop_info", "accounts", "password", "login_id", "phone", "account_name",
                            "子账号", "shop_key", "downstream_task_ids"):
                    editable.pop(key, None)
                    if key in current:
                        editable[key] = current[key]
                for flag in store.COLLECTORS.get(row["job"], {}).get("children", {}):
                    if not isinstance(editable.setdefault(flag, current.get(flag, True)), bool):
                        raise HTTPException(400, f"{flag} 必须是布尔值")
            for key in ("_workflow_name", "_split", "_waiting", "_paginate", "fanout", "_downstream_config", "downstream_task_id", "upstream_task_id"):
                editable.pop(key, None)
                if key in current:
                    editable[key] = current[key]
            current = editable
            current["run_device_id"] = row["device_ids"]

        conn.execute(
            "UPDATE dispatch_tasks SET payload_json = ?, updated_at = ? WHERE task_id = ?",
            (json.dumps(current, ensure_ascii=False), store.format_iso(store.utc_now()), task_id),
        )
        updated = store.get_dispatch_by_id(conn, task_id)
    publish_task_event(kind="task_updated", task=updated)
    return updated


@router.post(
    "/dispatch-tasks/{task_id}/cancel",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_cancel_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        _guard_update_running_tasks(db.conn, [task_id])
        row = store.cancel_dispatch(db.conn, task_id)
        db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    publish_task_event(kind="task_updated", task=row)
    return row


@router.post(
    "/dispatch-tasks/{task_id}/pause",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_pause_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        row = store.pause_dispatch(db.conn, task_id)
        db.conn.commit()
    if not row or row.get("status") != "已暂停":
        raise HTTPException(400, "仅计划中/排队中可暂停")
    publish_task_event(kind="task_updated", task=row)
    return row


@router.post(
    "/dispatch-tasks/{task_id}/requeue",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_requeue_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        _guard_update_running_tasks(db.conn, [task_id])
        before = store.get_dispatch_by_id(db.conn, task_id)
        if before and before["job"] == "legacy_channel_copy":
            raise HTTPException(409, before["payload"]["copy_note"])
        row = store.requeue_dispatch_by_id(db.conn, task_id)
        downstream_id = (row or {}).get("payload", {}).get("downstream_task_id")
        downstream_exists = downstream_id and store.get_dispatch_by_id(db.conn, downstream_id)
        db.conn.commit()
    if not row:
        raise HTTPException(404, "task not found")
    if row["status"] not in (STATUS_QUEUED, "重启中"):
        if downstream_exists:
            raise HTTPException(409, f"下游任务 {downstream_id} 仍存在。请先确认是否在任务管理中删除它，再重启上游。")
        raise HTTPException(409, "当前状态或历史下游配置不支持重启")
    publish_task_event(kind="task_updated", task=row)
    return row


@router.post(
    "/dispatch-tasks/{task_id}/run-now",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_run_now_dispatch(request: Request, task_id: str):
    """立即执行：计划中/暂停/排队/失败/成功 → 立刻排队可领。"""
    db = _db(request)
    with db.lock:
        before = store.get_dispatch_by_id(db.conn, task_id)
        if not before:
            raise HTTPException(404, "task not found")
        if before["job"] == "legacy_channel_copy":
            raise HTTPException(409, before["payload"]["copy_note"])
        if before.get("status") == "执行中":
            raise HTTPException(400, "任务执行中，请先重启或等待完成")
        row = store.run_now_dispatch(db.conn, task_id)
        db.conn.commit()
    if not row or row.get("status") != "排队中":
        raise HTTPException(400, "当前状态不可立即执行")
    publish_task_event(kind="task_updated", task=row)
    return row


@router.delete(
    "/dispatch-tasks/{task_id}",
    dependencies=[Depends(require_perm("dispatch:write"))],
)
def admin_delete_dispatch(request: Request, task_id: str):
    db = _db(request)
    with db.lock:
        _guard_update_running_tasks(db.conn, [task_id])
        if (store.get_dispatch_by_id(db.conn, task_id) or {}).get("status") in (STATUS_RUNNING, "取消中", "重启中"):
            raise HTTPException(409, "请先取消任务，待设备确认退出后再删除")
        ok = store.delete_dispatch(db.conn, task_id)
        db.conn.commit()
    if not ok:
        raise HTTPException(404, "task not found")
    publish_task_event(kind="task_deleted", task_id=task_id)
    return {"ok": True, "task_id": task_id}


@router.get("/dispatch-tasks/{task_id}/queue-info", dependencies=[Depends(require_perm("dispatch:read"))])
def admin_queue_info(request: Request, task_id: str, response: Response):
    """悬停时按需诊断。只返回任务编号和占用情况，避免把店铺凭据带到提示框。"""
    db = _db(request)
    response.headers["Cache-Control"] = "no-store"
    with db.lock:
        conn = db.conn
        task = store.get_dispatch_by_id(conn, task_id)
        if not task:
            raise HTTPException(404, "任务不存在")
        if task["status"] != STATUS_QUEUED:
            return {"status": task["status"], "devices": []}
        devices = {d["device_id"]: d for d in catalog.list_devices(conn)}
        # 与领取查询相同，按当前店铺账号读取限制，不能依赖创建任务时保存的旧快照。
        account = conn.execute(
            """SELECT a.login_device_ids_json FROM shop_accounts a JOIN shops s ON s.id=a.shop_id
               WHERE s.shop_key=? AND a.account_name=?""", (task["shop_key"], task["account_name"]),
        ).fetchone()
        allowed = json.loads(account["login_device_ids_json"] or "[]") if account else []
        candidates = task["device_ids"] or allowed or list(devices)
        active = {}
        for row in conn.execute("SELECT task_id, job, consumer, leased_until FROM dispatch_tasks WHERE status=?",
                                (STATUS_RUNNING,)):
            active.setdefault(row["consumer"], []).append(row)
        state = managed_update.read(conn)
        app = conn.execute("SELECT max_concurrency FROM apps WHERE job_name=?", (task["job"],)).fetchone()
        browser = task["job"] in store._BROWSER_JOBS
        limit = app["max_concurrency"] if app else 1
        # 全局额度不能按设备重新计算，否则其他机器占满时诊断仍显示可领。
        used = sum(r["job"] == task["job"] for group in active.values() for r in group)
        now = store._now()
        result = []
        for did in candidates:
            device = devices.get(did)
            runs = active.get(did, [])
            browsers = [r for r in runs if r["job"] in store._BROWSER_JOBS]
            # 浏览器共用一个位置，普通应用同时受各自上限和整机八个普通位置限制。
            remaining = (device["max_concurrency"] if device else 3) - len(runs)
            free = max(0, min(remaining, limit - used, 1 - len(browsers) if browser else 8 - len(runs) + len(browsers)))
            pause_reason = managed_update._pause_reason(state, did)
            if task["job"] in ("legacy_channel_copy", "doudian_prepare_feishu"):
                reason = "旧任务不可领取，请补齐配置后重新创建"
            elif allowed and did not in allowed:
                reason = "账号仅允许设备 " + "、".join(allowed)
            elif pause_reason:
                reason = pause_reason
            elif allowed and (not device or not device["enabled"]):
                reason = "账号绑定的设备未登记或已禁用"
            elif remaining <= 0:
                reason = "设备并发已满"
            elif browser and browsers:
                reason = "浏览器被占用"
            elif used >= limit:
                reason = f"应用全局并发已满（{used}/{limit}）"
            elif not free:
                reason = "普通任务名额已满"
            elif not device or not device["device_online"]:
                reason = "未收到近期设备心跳，请检查 Worker"
            else:
                reason = "当前有名额，等待 Worker 请求领取"
            if any(not r["leased_until"] or r["leased_until"] <= now for r in runs):
                reason += "，存在缺失或已过期租约，等待回收"
            elif runs and (not device or not device["device_online"]):
                reason += "，心跳异常但租约仍有效"
            result.append({"device_id": did, "reason": reason, "free": free, "limit": limit,
                           "running": [r["task_id"] for r in runs]})
        return {"status": task["status"], "devices": result}


def _guard_update_running_tasks(conn, task_ids):
    # 维护排空以 Worker 自然完成为准，后台操作不能提前移除执行中的任务。
    if managed_update.paused(conn) and set(task_ids).intersection(
        row["task_id"] for row in managed_update.running(conn)
    ):
        raise HTTPException(409, "维护期间请等待执行中的任务自然结束")


@router.get("/dispatch-tasks/{task_id}", dependencies=[Depends(require_perm("dispatch:read"))])
def admin_dispatch_detail(request: Request, task_id: str):
    """WebSocket 只传列表字段，详情和报错正文按单条任务读取。"""
    db = _db(request)
    with db.lock:
        row = store.get_dispatch_by_id(db.conn, task_id)
    if not row:
        raise HTTPException(404, "task not found")
    return row


@router.get("/dispatch-tasks/{task_id}/runs/{run_id}/output", dependencies=[Depends(require_perm("dispatch:read"))])
def admin_run_output(request: Request, task_id: str, run_id: str, response: Response):
    """仅点击输出时读取完整结果，分页刷新不重复传输商品资料。"""
    db = _db(request)
    with db.lock:
        row = db.conn.execute(
            "SELECT output_json FROM dispatch_log_runs WHERE task_id=? AND id=?", (task_id, run_id)
        ).fetchone()
    if not row or not row["output_json"]:
        raise HTTPException(404, "该批次没有保存输出")
    response.headers["Cache-Control"] = "no-store"
    return json.loads(row["output_json"])


@router.get("/dispatch-tasks/{task_id}/runs", dependencies=[Depends(require_perm("dispatch:read"))])
def admin_dispatch_runs(
    request: Request, task_id: str, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
):
    """执行记录分页独立于日志保留期，用于定位重跑与定时执行。"""
    db = _db(request)
    with db.lock:
        if not store.get_dispatch_by_id(db.conn, task_id):
            raise HTTPException(404, "任务不存在")
        return task_logs.list_runs(db.conn, task_id, limit, offset)


@router.get(
    "/dispatch-tasks/{task_id}/logs",
    dependencies=[Depends(require_perm("dispatch:read")), Depends(require_perm("log:read"))],
)
def admin_dispatch_logs(
    request: Request, task_id: str, run_id: str | None = None, after: int = Query(0, ge=0),
    before: int | None = Query(None, ge=1),
):
    """按任务 ID 读取执行日志，尚无落盘日志时仍返回已有任务错误。"""
    db = _db(request)
    with db.lock:
        task = store.get_dispatch_by_id(db.conn, task_id)
        if not task:
            raise HTTPException(404, "任务不存在")
        result = task_logs.read(db.conn, task_id, run_id, after, before)
    if run_id and not result["run_id"]:
        raise HTTPException(404, "该任务没有此执行批次")
    if result["runs"]:
        return result
    try:
        return logs_view.read_log_file("task_runs", f"{task_id}.log")
    except (FileNotFoundError, ValueError):
        return {"content": task["error"] or "", "truncated": False, "available": False}


@router.get("/logs/apps", dependencies=[Depends(require_perm("log:read"))])
def admin_log_apps():
    return {"items": [name for name in logs_view.list_log_apps() if name.rstrip(".").lower() != "task_runs"]}


@router.get("/logs", dependencies=[Depends(require_perm("log:read"))])
def admin_log_files(
    app: str = Query(..., description="日志子目录名，如 doudian_publish"),
    limit: int = Query(100, ge=1, le=500),
):
    if app.strip().rstrip(".").lower() == "task_runs":
        raise HTTPException(404, "日志目录不存在")
    try:
        return {"items": logs_view.list_log_files(app, limit=limit)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/logs/content", dependencies=[Depends(require_perm("log:read"))])
def admin_log_content(
    app: str = Query(...),
    file: str = Query(..., description="文件名 *.log"),
    tail_lines: int = Query(500, ge=1, le=5000),
):
    if app.strip().rstrip(".").lower() == "task_runs":
        raise HTTPException(404, "日志目录不存在")
    try:
        return logs_view.read_log_file(app, file, tail_lines=tail_lines)
    except FileNotFoundError:
        raise HTTPException(404, "log not found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
