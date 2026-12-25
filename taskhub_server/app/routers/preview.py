"""按设备订阅桌面预览。Redis 只维护最新一帧，连接断开后观看租约自动过期。"""

# asyncio 将同步数据库和 Redis 操作放到线程；base64 供浏览器直接展示 JPEG。
import asyncio
import base64
# hashlib 核对图片摘要；hmac 比较设备密钥；io 让 Pillow 只读取内存。
import hashlib
import hmac
import io
# time 记录服务端收图时间，lru_cache 复用 Redis 连接池。
import time
from functools import lru_cache

# FastAPI 分离 Worker 上传与管理端订阅，Pillow 检查图片类型和尺寸。
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from PIL import Image
# redis 通过短期键在不同服务进程间共享订阅。
from redis import Redis
from redis.exceptions import RedisError

from .. import catalog
from ..auth import require_token
from ..db import server_config
from ..events import redis_settings
from .managed_update import _keys
from .ws import _auth_ws

router = APIRouter()
_LIMIT = 160 * 1024


@lru_cache(maxsize=1)
def _cache():
    url, channel = redis_settings(server_config())
    if not url:
        raise RedisError("未配置预览缓存")
    return Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2), channel + ":preview:"


def _allowed(db, ids):
    # 预览由已认证 Worker 主动上传，Mesh 节点只用于交互式远控。
    with db.lock:
        return [r["device_id"] for r in catalog.list_devices(db.conn, enabled_only=True)
                if r["device_id"] in ids]


def _save(db, device, digest, image):
    cache, prefix = _cache()
    key = prefix + device
    if not cache.exists(key + ":watch"):
        return {"active": False}
    with db.lock:
        row = catalog.get_device(db.conn, device)
    if not row or not row["enabled"]:
        return {"active": False}
    if image:
        if hashlib.sha256(image).hexdigest() != digest:
            raise HTTPException(400, "预览摘要不一致")
        try:
            with Image.open(io.BytesIO(image), formats=["JPEG"]) as frame:
                if max(frame.size) > 640:
                    raise ValueError
                frame.load()
        except (OSError, ValueError, Image.DecompressionBombError):
            raise HTTPException(400, "预览图片无效") from None
    elif not digest or cache.hget(key, "digest") != digest.encode():
        return {"active": True, "cached": False}
    # 即使画面静止也更新确认时间；图片过期时要求下一次补传。
    fields = {"at": int(time.time())}
    if image:
        fields.update(image=image, digest=digest)
    cache.pipeline().hset(key, mapping=fields).expire(key, 60).execute()
    return {"active": True, "cached": True}


@router.post("/api/heartbeat/preview", dependencies=[Depends(require_token)])
async def _upload(request: Request, device: str, digest: str = ""):
    expected = _keys().get(device)
    if not isinstance(expected, str) or len(expected) < 24 or not hmac.compare_digest(
        expected.encode(), request.headers.get("X-Update-Key", "").encode()
    ):
        raise HTTPException(403, "设备身份无效")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > _LIMIT:
            raise HTTPException(413, "预览图片过大")
        data.extend(chunk)
    try:
        return await asyncio.to_thread(_save, request.app.state.db, device, digest, bytes(data))
    except RedisError:
        raise HTTPException(503, "预览缓存不可用") from None


def _frames(ids, seen):
    cache, prefix = _cache()
    pipe = cache.pipeline(transaction=False)
    for device in ids:
        key = prefix + device
        pipe.set(key + ":watch", "1", ex=12).hmget(key, "digest", "at")
    metadata = pipe.execute()[1::2]
    for device, (digest, at) in zip(ids, metadata):
        if not digest or not at:
            # 缓存过期时页面也可能已清空旧图，静止桌面恢复后仍需重发完整首帧。
            seen.pop(device, None)
            continue
        if seen.get(device) == (digest, at):
            continue
        item = {"device": device, "at": int(at)}
        if seen.get(device, (None,))[0] != digest:
            # 取图时再次读取摘要，避免并发上传导致版本与图片错位。
            digest, image = cache.hmget(prefix + device, "digest", "image")
            if not image:
                continue
            item["image"] = "data:image/jpeg;base64," + base64.b64encode(image).decode()
        seen[device] = (digest, at)
        yield item


@router.websocket("/api/ws/previews")
async def _subscribe(socket: WebSocket):
    await socket.accept()
    try:
        # 首条消息携带登录态，避免令牌出现在代理访问日志。
        body = await asyncio.wait_for(socket.receive_json(), 5)
        ids = body.get("ids") if isinstance(body, dict) else None
        if (not isinstance(ids, list) or not 0 < len(ids) <= 100 or not all(isinstance(i, str) for i in ids)
                or not isinstance(body.get("token"), str)):
            return
        db = socket.app.state.db
        seen = {}
        for tick in range(3600):
            if tick % 10 == 0:
                user = await asyncio.to_thread(_auth_ws, body.get("token"), db)
                if not user or user["auth_type"] != "jwt" or not (
                    {"device:read", "device:write"} <= set(user["permissions"])
                    or {"user:admin", "role:admin"} <= set(user["permissions"])
                ):
                    return
                allowed = await asyncio.to_thread(_allowed, db, set(ids))
                if not allowed:
                    return
            for frame in await asyncio.to_thread(lambda: list(_frames(allowed, seen))):
                await socket.send_json(frame)
            # 通过接收关闭帧及时释放租约，不为断开的页面持续采集。
            try:
                await asyncio.wait_for(socket.receive_text(), 1)
                return
            except asyncio.TimeoutError:
                pass
    except (RedisError, WebSocketDisconnect, ValueError, asyncio.TimeoutError):
        return
    finally:
        if socket.client_state.name == "CONNECTED":
            await socket.close()
