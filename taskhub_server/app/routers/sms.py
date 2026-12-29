"""单企业验证服务。独立 Server 按授权渠道接收验证结果，绝不存储短信原文或验证码。

复用调度库事务和单活动 Server 锁。小规模企业的短期请求采用有界集合，
对同一号码串行分配，只有原设备可以读取并一次性确认结果。
"""
from copy import deepcopy  # 只在状态变化时写回，轮询不会反复更新同一行。
from contextlib import contextmanager  # 在锁内统一提交或回滚，避免并发创建两份请求。
from hashlib import sha256  # 持久化高熵接入密钥的摘要。
from secrets import compare_digest, token_urlsafe  # 生成随机请求标识和独立的渠道密钥。
from time import time  # 用服务端时间控制有效期，避免设备时钟偏差。
from typing import Literal  # 限制可信渠道允许提交的状态。

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response  # 路由与权限注入。
from pydantic import BaseModel, ConfigDict, Field  # 拒绝正文、验证码等未声明字段。

from ..auth import require_token
from ..services.sms import _next_status
from ..settings import get_setting, set_setting
from .plugins import identity
from .settings_api import _server_admin

router = APIRouter(tags=["短信验证"])
_ADMIN = "/api/admin/settings/sms"
_DEVICE = "/api/worker/sms/requests"
_KEY = "sms.verification.v1"
_ALIAS = r"^[a-zA-Z][a-zA-Z0-9_-]{0,47}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Policy(_Strict):
    enabled: bool = False
    source: str = Field(default="enterprise", pattern=_ALIAS)
    ttl: int = Field(default=120, ge=30, le=300)
    # 每个企业号码只登记一个别名，服务端无需保管真实手机号。
    lines: list[str] = Field(default_factory=list, max_length=100)


class _Start(_Strict):
    line: str = Field(pattern=_ALIAS)
    platform: str = Field(pattern=_ALIAS)
    scene: str = Field(pattern=_ALIAS)


class _Result(_Start):
    source: str = Field(pattern=_ALIAS)
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    outcome: Literal["verified", "denied", "manual"]


@contextmanager
def _state(db):
    with db.lock:
        conn = db.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            data = get_setting(conn, _KEY)
            if data is None:
                data = {"policy": _Policy().model_dump(), "items": {}, "digest": ""}
            before = deepcopy(data)
            now = int(time())
            # 保留短期状态供管理人员排查，过期请求永远无法恢复为已验证。
            for rid, item in list(data["items"].items()):
                if item["expires"] + 3600 <= now:
                    del data["items"][rid]
                elif item["expires"] <= now and item["status"] in ("pending", "verified"):
                    item["status"] = "expired"
            yield data, now
            if before != data:
                set_setting(conn, _KEY, data)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise


def _cleanup(db):
    """沿用网关定时维护，空闲企业也会清理过期记录。"""
    with _state(db):
        pass


@router.get(_ADMIN, dependencies=[Depends(_server_admin)])
def _overview(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with _state(request.app.state.db) as (state, _):
        rows = sorted(({**item, "reference": rid[:8]} for rid, item in state["items"].items()),
                      key=lambda row: row["created"], reverse=True)
        return {"policy": state["policy"], "ready": bool(state["digest"]), "records": rows[:100]}


@router.put(_ADMIN, dependencies=[Depends(_server_admin)])
def _configure(body: _Policy, request: Request):
    import re  # 与创建请求时使用同一别名约束，防止写入实际手机号。
    if len(set(body.lines)) != len(body.lines) or any(not re.fullmatch(_ALIAS, v) for v in body.lines):
        raise HTTPException(422, "线路别名必须唯一，以字母开头，只含字母、数字、下划线和短横线")
    with _state(request.app.state.db) as (state, _):
        if body.enabled and (not body.lines or not state["digest"]):
            raise HTTPException(409, "请先生成渠道密钥并配置线路")
        if state["policy"] != body.model_dump():
            _cancel(state)
            if state["policy"]["source"] != body.source:
                if body.enabled:
                    raise HTTPException(409, "请先停用并保存新来源，再为其生成密钥")
                state["digest"] = ""
            state["policy"] = body.model_dump()
    return {"ok": True}


def _cancel(state):
    for item in state["items"].values():
        if item["status"] in ("pending", "verified"):
            item["status"] = "cancelled"


@router.post(_ADMIN + "/rotate", dependencies=[Depends(_server_admin)])
def _rotate(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    key = token_urlsafe(32)
    with _state(request.app.state.db) as (state, _):
        _cancel(state)
        state["digest"] = sha256(key.encode()).hexdigest()
    return {"key": key}


@router.post(_DEVICE, dependencies=[Depends(require_token)])
def _start(body: _Start, request: Request, device=Depends(identity)):
    from secrets import token_hex  # 请求号必须由服务端随机生成，不能用手机号推算。
    with _state(request.app.state.db) as (state, now):
        policy = state["policy"]
        if not policy["enabled"] or body.line not in policy["lines"]:
            raise HTTPException(403, "短信服务或线路未启用")
        items = state["items"]
        if any(x["line"] == body.line and x["status"] in ("pending", "verified") for x in items.values()):
            raise HTTPException(409, "该线路已有进行中的验证，请等待完成或过期")
        if len(items) >= 1000:
            raise HTTPException(429, "短期验证记录已满，请稍后重试")
        rid = token_hex(16)
        items[rid] = {**body.model_dump(), "source": policy["source"], "device": device,
                      "created": now, "expires": now + policy["ttl"], "status": "pending"}
        return {"request_id": rid, **items[rid]}


@router.post("/api/sms/results")
def _result(body: _Result, request: Request, x_sms_key: str = Header(default="")):
    with _state(request.app.state.db) as (state, _):
        if not state["policy"]["enabled"] or not compare_digest(
                state["digest"], sha256(x_sms_key.encode()).hexdigest()):
            raise HTTPException(403, "渠道未授权")
        item = state["items"].get(body.request_id)
        fields = ("source", "line", "platform", "scene")
        if not item or any(item[k] != getattr(body, k) for k in fields):
            raise HTTPException(404, "无法关联验证请求")
        item["status"] = _next_status(item["status"], body.outcome)
        rejected = item["status"] != body.outcome
    # 异常必须在事务成功提交后抛出，避免回滚刚写入的冲突标记。
    if rejected:
        raise HTTPException(409, "请求已结束或结果冲突")
    return {"ok": True}


def _owned(state, rid, device):
    item = state["items"].get(rid)
    if not item or item["device"] != device:
        raise HTTPException(404, "找不到本设备的验证请求")
    return item


@router.get(_DEVICE + "/{rid}", dependencies=[Depends(require_token)])
def _status(rid: str, request: Request, response: Response, device=Depends(identity)):
    response.headers["Cache-Control"] = "no-store"
    with _state(request.app.state.db) as (state, _):
        return dict(_owned(state, rid, device))


@router.post(_DEVICE + "/{rid}/consume", dependencies=[Depends(require_token)])
def _consume(rid: str, request: Request, device=Depends(identity)):
    with _state(request.app.state.db) as (state, _):
        item = _owned(state, rid, device)
        if item["status"] != "verified":
            raise HTTPException(409, "验证尚未通过、已过期或已消费")
        item["status"] = "consumed"
    return {"status": "consumed"}
