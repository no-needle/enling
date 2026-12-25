"""隔离真实屏幕与 Redis，核对权限、按需采集和静态帧去重。"""

# hashlib 和 io 为测试图构造摘要与内存字节流。
import hashlib
import io
# MagicMock 模拟 Redis 管道及数据库锁。
from unittest.mock import MagicMock

# FastAPI 测试客户端仅访问进程内路由；Pillow 生成不含真实桌面的图像。
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from taskhub_server.app.routers import preview


def test_preview_uses_https_backup_only(monkeypatch):
    """主调度走内网 HTTP 时，截图只能交给已配置的 HTTPS 客户端。"""
    from scheduler import preview as worker

    thread = MagicMock()
    monkeypatch.setattr(worker.threading, "Thread", thread)
    monkeypatch.setattr(worker, "os", MagicMock(name="windows", getenv=lambda k, default: "x" * 32))
    worker.os.name = "nt"
    client = MagicMock(base_url="http://internal", _backup=None)
    worker._start_preview(client, "one")
    thread.assert_not_called()
    client._backup = MagicMock(base_url="https://example.org")
    worker._start_preview(client, "one")
    assert thread.call_args.kwargs["args"][0] is client._backup


def test_worker_waits_for_demand_and_skips_duplicate(monkeypatch):
    """空闲仅探测，收到订阅才传图，相同画面不重复上传。"""
    from scheduler import preview as worker

    session = MagicMock()
    session.__enter__.return_value = session
    session.post.return_value.json.side_effect = [
        {"active": False}, {"active": True}, {"active": True, "cached": True}, {"active": False},
    ]
    monkeypatch.setattr(worker.requests, "Session", lambda: session)
    monkeypatch.setattr(worker, "_capture", lambda: b"frame")
    stop = MagicMock()
    stop.is_set.side_effect = [False] * 4 + [True]
    worker._preview_loop(MagicMock(base_url="https://example.org"), "worker", stop, "test")
    assert [call.kwargs["data"] for call in session.post.call_args_list] == [b"", b"", b"frame", b""]
    assert [call.args[0] for call in stop.wait.call_args_list] == [8, 0, 3, 8]


def test_preview_upload(monkeypatch):
    app = FastAPI()
    app.include_router(preview.router)
    app.state.db = MagicMock()
    app.dependency_overrides[preview.require_token] = lambda: None
    client = TestClient(app)
    key = "a" * 32
    monkeypatch.setattr(preview, "_keys", lambda: {"worker": key})
    cache = MagicMock()
    monkeypatch.setattr(preview, "_cache", lambda: (cache, "test:"))
    # 未安装远控代理的 Worker 也能通过自己的设备密钥上传缩略图。
    row = {"device_id": "worker", "enabled": True, "mesh_node_id": ""}
    monkeypatch.setattr(preview.catalog, "get_device", lambda *a: row)
    monkeypatch.setattr(preview.catalog, "list_devices", lambda conn, enabled_only: [row] if enabled_only else [])
    assert preview._allowed(app.state.db, {"worker", "unknown"}) == ["worker"]
    url = "/api/heartbeat/preview?device=worker"
    assert client.post(url).status_code == 403
    client.headers.update({"X-Update-Key": key})
    cache.exists.return_value = False
    assert client.post(url).json() == {"active": False}
    cache.exists.return_value = True
    assert client.post(url).json()["cached"] is False
    assert client.post(url, content=b"bad").status_code == 400
    stream = io.BytesIO()
    Image.new("RGB", (64, 36)).save(stream, "JPEG")
    data = stream.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    assert client.post(url + "&digest=" + digest, content=data).json()["cached"]
    cache.pipeline.return_value.hset.return_value.expire.assert_called_with("test:worker", 60)
    cache.hget.return_value = digest.encode()
    assert client.post(url + "&digest=" + digest).json()["cached"]
    assert "image" not in cache.pipeline.return_value.hset.call_args.kwargs["mapping"]


def test_stream_only_sends_changed_images(monkeypatch):
    cache = MagicMock()
    monkeypatch.setattr(preview, "_cache", lambda: (cache, "test:"))
    pipe = cache.pipeline.return_value
    pipe.execute.return_value = [True, (b"digest", b"100")]
    cache.hmget.return_value = [b"digest", b"jpeg"]
    seen = {}
    assert list(preview._frames(["one"], seen))[0]["image"].startswith("data:image/jpeg")
    assert not list(preview._frames(["one"], seen))
    pipe.execute.return_value = [True, (b"digest", b"103")]
    assert list(preview._frames(["one"], seen)) == [{"device": "one", "at": 103}]
    cache.hmget.assert_called_once()
    pipe.execute.return_value = [True, (None, None)]
    assert not list(preview._frames(["one"], seen))
    pipe.execute.return_value = [True, (b"digest", b"170")]
    assert "image" in list(preview._frames(["one"], seen))[0]
    assert cache.hmget.call_count == 2


def test_preview_requires_management_login(monkeypatch):
    app = FastAPI()
    app.include_router(preview.router)
    app.state.db = MagicMock()
    monkeypatch.setattr(preview, "_auth_ws", lambda *a: {"auth_type": "gateway", "permissions": []})
    with TestClient(app).websocket_connect("/api/ws/previews") as ws:
        ws.send_json({"ids": ["one"], "token": "gateway"})
        assert ws.receive()["type"] == "websocket.close"
