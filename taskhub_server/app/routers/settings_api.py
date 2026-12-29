# -*- coding: utf-8 -*-
"""按应用、店铺共享的上架渠道设置。

"""

from __future__ import annotations

from hashlib import sha256  # 用固定长度的飞书记录摘要标识提交回执。
import json  # 批量解析网关配置表中的 JSON，避免每次列表刷新都逐店查询。

# FastAPI 负责路由、权限检查和错误状态码。
from fastapi import APIRouter, Depends, HTTPException, Request, Response
# Pydantic 在写库前限制批量操作范围并校验输入。
from pydantic import BaseModel, Field

from .. import server_options
from ..db import server_config
from taskhub_contracts.publishing import PUBLISH_FLOWS
from ..auth import require_perm, require_token
from .. import catalog, store, settings as hub_settings

admin_router = APIRouter(prefix="/api/admin/settings", tags=["settings"])
worker_router = APIRouter(
    prefix="/api/worker",
    tags=["worker"],
    dependencies=[Depends(require_token)],
)


# 沿用 hub_settings，每家店一个键。店名变化不影响原设置，也不会覆盖其他设备的选择。
_LIVE_DOWNGRADE = frozenset(job for job, rule in PUBLISH_FLOWS.items() if rule.get("downgrade") == "live")
# 渠道名复用派单声明。新增平台不自动获得降级权限，授权范围仍限制为原有三个应用。
_CHANNELS = {job: rule["channel"] for job, rule in PUBLISH_FLOWS.items() if rule.get("downgrade")}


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
    pause: bool = False  # 仅允许 Worker 上报单店发布禁令。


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
    # 暂停优先于迟到的自动降级，只有管理员可解除，重复上报保留首次时间。
    paused = current.get("source") == "platform_hold"
    if paused and browser is not None and source != "platform_hold" and (source != "manual" or browser):
        raise HTTPException(409, "该店已暂停自动发品，请先核对平台限制")
    if browser is not None and (current["browser"] != browser or paused != (source == "platform_hold")):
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
            # 关闭降级只取消选路，不能让之前被平台禁止的店铺自动恢复提交。
            if shop and job == "doudian_publish":
                holds = _mode_settings(db.conn, job)
                if any(isinstance(v, dict) and v.get("source") == "platform_hold" for v in holds.values()):
                    row = _mode_row(db.conn, job, _shops(db.conn, job, shop)[0], cache=holds)
                    if row["source"] == "platform_hold":
                        return {"enabled": False, "items": [row]}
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
            if source != "platform_hold" and not _enabled(conn, job):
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
    if body.pause:
        raise HTTPException(400, "暂停标记仅用于平台拒绝上报")
    return _change_modes(request, body, "manual", job)


@worker_router.post(_MODE_PATH, dependencies=[Depends(require_perm("app:write", "shop:read"))])
def _report_refusal(request: Request, body: _ModeChange):
    # 自动上报仅接受单店降级，不能通过上报批量切换或恢复 API。
    if body.pause and not body.browser and body.shop.strip() and not body.shop_ids:
        return _change_modes(request, body, "platform_hold")
    if body.pause or not body.browser or not body.shop.strip() or body.shop_ids:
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


@worker_router.post(
    "/publish-modes/{job}",
    dependencies=[Depends(require_perm("app:write", "shop:read"))],
)
def _report_tmall_downgrade(request: Request, body: _ModeChange, job: str):
    """Worker 上报接口触发的自动降级。

    抖店继续走既有的 ``/doudian-publish-modes``（含平台禁发的暂停标记）；
    天猫目前只允许风控触发的单店网页操作降级，不接受批量、解除
    或暂停标记，避免把自动上报当成管理员的手动切换接口。
    """
    if job != "tmall_publish":
        raise HTTPException(400, "仅支持天猫上架上报自动降级")
    if body.pause or not body.browser or body.shop_ids or not body.shop.strip():
        raise HTTPException(400, "仅支持单店上报风控降级")
    return _change_modes(request, body, "automatic", job)



class _TmallReceipt(BaseModel):
    shop: str
    record: str
    mode: str
    owner: str
    action: str
    item_id: str = ""


@worker_router.post("/tmall-publish-receipt", dependencies=[Depends(require_perm("app:write", "shop:read"))])
def _tmall_receipt(request: Request, body: _TmallReceipt):
    """网页与接口共用提交占位。关闭降级、切换设备都不会删除回执。"""
    if not all(v.strip() for v in (body.shop, body.record, body.owner)) or body.mode not in ("formal", "draft"):
        raise HTTPException(400, "缺少店铺、商品记录或合法提交模式")
    db = request.app.state.db
    with db.lock:
        conn = db.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            shop = _shops(conn, "tmall_publish", body.shop.strip())[0]
            digest = sha256(body.record.strip().encode()).hexdigest()[:40]
            key = f"tm:{shop['id']}:{body.mode}:{digest}"
            old = hub_settings.get_setting(conn, key)
            if body.action == "check":
                # 前置查询只减少无效上传，真正的互斥仍在点击前执行。
                if old is not None:
                    raise HTTPException(409, "商品已提交或待核实，请先核查天猫后台")
            elif body.action == "reserve":
                if old is not None:
                    raise HTTPException(409, "已有提交回执或结果待核实，请先核查天猫后台")
                # 唯一键 INSERT 让不同网关进程也只能有一个获准发送提交。
                conn.execute("INSERT INTO hub_settings (`key`,value_json,updated_at) VALUES (?,?,CURRENT_TIMESTAMP)",
                             (key, json.dumps({"owner": body.owner, "state": "pending"})))
            elif not old or old.get("state") != "pending" or old.get("owner") != body.owner:
                raise HTTPException(409, "禁止修改其他执行轮次的回执")
            elif body.action == "complete" and body.item_id.strip().isdigit():
                hub_settings.set_setting(conn, key, {"state": "complete", "item_id": body.item_id.strip()})
            elif body.action == "rejected":
                # 仅在明确未提交或平台明确返回字段拒绝时释放。
                conn.execute("DELETE FROM hub_settings WHERE `key`=?", (key,))
            else:
                raise HTTPException(400, "无效的提交回执")
            conn.commit()
            return {"ok": True}
        except Exception:
            conn.rollback()
            raise
