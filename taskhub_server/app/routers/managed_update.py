"""管理员按设备管理更新。Worker 轮询绑定设备密钥，网页操作绑定当前尝试 ID。"""

# hmac：常量时间比较单设备更新密钥。
from hmac import compare_digest
# json / os：读取 Server 本机配置的设备密钥表。
import json
import os
# time：标记设备最近一次控制轮询。
import time
# typing：约束控制接口允许的反馈类型。
from typing import Literal

# FastAPI 和 Pydantic：校验更新配置并限制接口权限。
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from .. import catalog, managed_update as update
from ..auth import require_admin, require_token

async def require_update_admin(principal: dict = Depends(require_admin)):
    # Worker 共用的网关口令不能发起软件更新，必须使用登录后的管理员身份。
    permissions = set(principal.get("permissions", ()))
    if principal.get("auth_type") != "jwt" or not {"user:admin", "role:admin"} <= permissions:
        raise HTTPException(403, "仅登录后的管理员可管理版本更新")


admin = APIRouter(prefix="/api/admin/managed-update", dependencies=[Depends(require_update_admin)])
worker = APIRouter(prefix="/api/managed-update", dependencies=[Depends(require_token)])


class LocalTarget(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    service: str = Field(default="", max_length=256)


class UpdateRequest(BaseModel):
    scope: Literal["legacy", "server", "worker"] = "legacy"
    server: LocalTarget | None = None
    workers: dict[str, LocalTarget] = Field(max_length=100)


class WorkerPoll(BaseModel):
    device: str = Field(max_length=128)
    boot: str = Field(max_length=64)
    version: str = Field(max_length=64)
    batch: str = Field(default="", max_length=64)
    report: str = Field(default="", max_length=32)
    target: str = Field(default="", max_length=40)
    error: str = Field(default="", max_length=512)


class WorkerAction(BaseModel):
    device: str = Field(min_length=1, max_length=128)
    batch: str = Field(min_length=1, max_length=64)
    action: Literal["cancel", "retry"]


class ServerAction(BaseModel):
    batch: str = Field(min_length=1, max_length=64)


class ServerSchedule(BaseModel):
    enabled: bool
    time: str = Field(default="03:00", pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    server: LocalTarget | None = None


class DockerPoll(BaseModel):
    batch: str = Field(default="", max_length=64)
    command_id: str = Field(default="", max_length=64)
    report: Literal["", "prepared", "deployed"] = ""
    target: str = Field(default="", max_length=40)
    error: str = Field(default="", max_length=512)


class StoppedTask(BaseModel):
    task_id: str
    consumer: str
    queue: Literal["dispatch", "product"]


def _keys():
    try:
        keys = json.loads(os.getenv("TASKHUB_UPDATE_WORKER_KEYS", "{}"))
    except ValueError:
        return {}
    return keys if isinstance(keys, dict) else {}


def _docker_agent_online(app):
    # 在线状态是本进程接到轮询的时间。容器重建后要重新看到宿主机轮询。
    seen = getattr(app.state, "docker_update_last_seen", None)
    return seen is not None and time.monotonic() - seen < 30


def _validate_devices(conn, selected):
    """开始和重试走相同的授权检查，停用的设备仍可结束旧记录。"""
    if not selected:
        return
    registered = {key for key, value in _keys().items() if isinstance(value, str) and len(value) >= 24}
    unregistered = set(selected) - registered
    if unregistered:
        raise HTTPException(400, f"设备未配置独立更新密钥：{'、'.join(sorted(unregistered))}")
    devices = {item["device_id"] for item in catalog.list_devices(conn, enabled_only=True)}
    if set(selected) - devices:
        raise HTTPException(400, "更新批次只能包含已启用的 Worker 设备")


def _check_server_action(state, body):
    # 老页面没有请求体。新页面绑定原 Server 批次，防止另一个窗口已结束维护并开始了单机更新。
    if body and (body.batch != state.get("batch") or state.get("scope") == "worker"):
        raise HTTPException(409, "Server 更新记录已变化，请刷新进度")


@admin.get("")
def status(request: Request):
    db = request.app.state.db
    with db.lock:
        state = update.read(db.conn)
        if state:
            state["running_tasks"] = update.running(db.conn)
            if not update._server_active(state):
                state["running_tasks"] = [
                    task for task in state["running_tasks"]
                    if state.get("workers", {}).get(task["consumer"], {}).get("status") in update._WORKER_BUSY
                ]
            devices = {item["device_id"]: item for item in catalog.list_devices(db.conn)}
            for key, item in state.get("workers", {}).items():
                item["online"] = devices.get(key, {}).get("rpa_online", False)
                item["agent_online"] = time.time() - item.get("last_seen", 0) < 60
        state["server_active"] = update._server_active(state)
        state["worker_active"] = update._worker_active(state)
        state["deployment_mode"] = update.deployment_mode()
        if state["deployment_mode"] == "docker":
            state["server_revision"] = update.docker_revision()
            state["docker_agent_online"] = _docker_agent_online(request.app)
        # 仅在状态响应中解释等待原因，避免每两秒写入数据库。
        schedule = state.get("schedule") or {}
        if schedule.get("enabled"):
            now = update.datetime.now(update.timezone(update.timedelta(hours=8)))
            if schedule["mode"] != state["deployment_mode"]:
                state["schedule_hint"] = "部署方式已变化，请重新保存定时设置"
            elif update._due_date(schedule, now):
                if state["server_active"]:
                    state["schedule_hint"] = "计划已到点，等待当前 Server 维护结束"
                elif schedule["mode"] == "docker" and not state.get("docker_agent_online"):
                    state["schedule_hint"] = "计划已到点，等待宿主机代理上线"
                elif schedule["mode"] == "docker" and not state.get("server_revision"):
                    state["schedule_hint"] = "计划已到点，当前镜像缺少版本标识"
                else:
                    state["schedule_hint"] = "计划已到点，等待启动"
            elif (now.strftime("%H:%M") > schedule["time"]
                  and schedule.get("last_started") != now.date().isoformat()):
                # 旧配置没有保存时间，只展示可证实的事实，不推断代理离线或执行失败。
                state["schedule_hint"] = "今天的计划时间已过，未记录定时启动。下次将于明天尝试。"
    return state


@admin.post("/schedule")
def save_schedule(request: Request, body: ServerSchedule):
    mode = update.deployment_mode()
    if body.enabled and mode == "disabled":
        raise HTTPException(400, "Server 未启用托管更新")
    if body.enabled and mode == "windows" and not body.server:
        raise HTTPException(400, "请填写 Server 代码目录")
    db = request.app.state.db
    with db.lock:
        state = update.read(db.conn)
        previous = state.get("schedule") or {}
        # 修改时间后同日可按新时间执行。重复保存同一计划不能重置去重日期。
        unchanged = previous.get("time") == body.time and previous.get("mode") == mode
        state["schedule"] = {
            "enabled": body.enabled,
            "time": body.time,
            "mode": mode,
            "server": {"path": body.server.path} if mode == "windows" and body.server else None,
            "last_started": previous.get("last_started") if unchanged else None,
            "configured_at": previous.get("configured_at", 0) if unchanged and previous.get("enabled") else time.time(),
        }
        update.save(db.conn, state)
    return status(request)


@admin.post("")
def start(request: Request, body: UpdateRequest):
    mode = update.deployment_mode()
    if body.scope == "worker":
        if body.server is not None or not body.workers:
            raise HTTPException(400, "请选择至少一台 Worker")
    elif body.scope == "server" and body.workers:
        raise HTTPException(400, "Server 更新不能同时选择 Worker")
    if body.scope != "worker" and mode == "disabled":
        raise HTTPException(400, "Server 未启用托管更新")
    if body.scope != "worker" and mode == "docker":
        if body.server is not None:
            raise HTTPException(400, "Docker Server 的代码目录和 Compose 由宿主机配置")
        if not update.docker_revision():
            raise HTTPException(409, "当前镜像没有 Git 版本标识，请先部署带版本的镜像")
        if not _docker_agent_online(request.app):
            raise HTTPException(409, "Docker 宿主机更新代理未在线")
    elif body.scope != "worker":
        service = os.getenv("TASKHUB_UPDATE_RESTART_TASK", "").strip()
        if body.server is None:
            raise HTTPException(400, "请填写 Server 代码目录")
        body.server.service = service
    db = request.app.state.db
    with db.lock:
        _validate_devices(db.conn, body.workers)
        try:
            return update.start(
                db.conn,
                body.server.model_dump() if body.server else None,
                {key: value.model_dump() for key, value in body.workers.items()},
                mode=mode,
                scope=body.scope,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc


@admin.post("/worker-action")
def worker_action(request: Request, body: WorkerAction):
    db = request.app.state.db
    with db.lock:
        state = update.read(db.conn)
        if body.action == "retry":
            _validate_devices(db.conn, [body.device])
        try:
            update._worker_action(state, body.device, body.batch, body.action)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        update.save(db.conn, state)
        return state


@admin.post("/retry")
def retry(request: Request, body: ServerAction | None = None):
    db = request.app.state.db
    with db.lock:
        state = update.read(db.conn)
        _check_server_action(state, body)
        if state.get("phase") != "blocked":
            raise HTTPException(409, "当前阶段不可重试")
        resume = state.get("resume_phase", "workers")
        if state.get("scope") == "worker":
            # 兼容旧页面的整批重试，每台失败设备都要重新从本机发布分支预检。
            failed = {key: row for key, row in state["workers"].items() if row["status"] == "失败"}
            _validate_devices(db.conn, failed)
            for key, item in failed.items():
                update._worker_action(state, key, item["batch"], "retry")
            update.save(db.conn, state)
            return state
        if not update._independent(state):
            # 仅原混合批次会在重试 Server 时推动关联 Worker。
            for item in state["workers"].values():
                if resume == "verify" and item["status"] != "已更新":
                    item.update(status="待核验", error="")
                elif item["status"] in ("失败", "重启中"):
                    item.update(status="已检查" if resume == "workers" else "等待", error="")
        update.phase(state, "workers" if resume == "server_restart" else resume)
        update.save(db.conn, state)
        return state


@admin.post("/confirm-stopped")
def confirm_stopped(request: Request, body: StoppedTask):
    db = request.app.state.db
    with db.lock:
        state = update.read(db.conn)
        try:
            update.confirm_stopped(db.conn, state, body.task_id, body.consumer, body.queue)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    return status(request)


@admin.post("/abort")
def abort(request: Request, body: ServerAction | None = None):
    db = request.app.state.db
    with db.lock:
        state = update.read(db.conn)
        _check_server_action(state, body)
        if state.get("scope") == "worker":
            # 旧页面只提供整批结束。正在安装的机器不能被整批放行，新页面可分别处理其他设备。
            items = state["workers"]
            if any(item["status"] in {"已检查", "重启中"} for item in items.values()):
                raise HTTPException(409, "存在已下发安装的设备，请单独处理其他设备")
            for key, item in items.items():
                if item["status"] in {"等待", "检查中", "失败"}:
                    update._worker_action(state, key, item["batch"], "cancel")
            update.save(db.conn, state)
            return state
        # Docker 预检阶段宿主机尚未收到重建命令，可结束维护。
        cancellable = {"drain", "prepare", "server_check"} if state.get("server_mode") == "docker" else {"drain", "prepare"}
        if state.get("phase") not in cancellable and not (
            state.get("phase") == "blocked" and state.get("resume_phase") in cancellable
        ):
            raise HTTPException(409, "Server 部署可能已经开始，请确认部署结果或重试")
        update.phase(state, "aborted")
        update.save(db.conn, state)
        return state


@worker.post("/poll")
def poll(request: Request, body: WorkerPoll, x_update_key: str = Header(default="")):
    expected = _keys().get(body.device)
    if not isinstance(expected, str) or len(expected) < 24 or not compare_digest(expected.encode(), x_update_key.encode()):
        raise HTTPException(403, "设备更新身份校验失败")
    db = request.app.state.db
    with db.lock:
        return update.worker_poll(db.conn, body.device, body)


@worker.post("/docker/poll")
def poll_docker(request: Request, body: DockerPoll, x_update_key: str = Header(default="")):
    # 独立于网页管理员和每台 Worker 的密钥。宿主机只领取固定动作。
    expected = os.getenv("TASKHUB_UPDATE_DOCKER_KEY", "").strip()
    if len(expected) < 24 or not compare_digest(expected.encode(), x_update_key.encode()):
        raise HTTPException(403, "Docker 宿主机更新身份校验失败")
    db = request.app.state.db
    with db.lock:
        try:
            response = update.docker_poll(db.conn, body)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        request.app.state.docker_update_last_seen = time.monotonic()
        return response
