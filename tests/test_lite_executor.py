"""验证轻量版的发布边界、离线签名执行和专用领单，所有设备和密钥只在测试期间存在。"""
# json 生成设备配置，pathlib 定位仓库插件，zipfile 核对实际发布内容。
import json
from pathlib import Path
from zipfile import ZipFile
# subprocess 启动隔离解释器，sys 选择当前测试使用的 Python。
import subprocess
import sys

# cryptography 临时创建签名密钥，确保测试无需官方私钥。
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption
# FastAPI 客户端在本进程验证设备鉴权和真实领取 SQL。
from fastapi.testclient import TestClient

import enling_plugins as pkg
import enling_runtime as runtime
from scripts.build_lite import _build
from taskhub_server.app import store, task_logs
from taskhub_server.app.main import create_app
from taskhub_server.app.routers import plugins


def test_lite_filter(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-only")
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS", json.dumps({"lite": "k"*32}))
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    job = "plugin_order_summary"
    monkeypatch.setattr(plugins, "ready", lambda device: [dict(id=job, version="1.1.0")])
    with TestClient(create_app(db_path=tmp_path / "lite.sqlite")) as client:
        conn = client.app.state.db.conn
        for name in ("builtin", job):
            store.create_app(conn, job_name=name)
            store.create_dispatch_task(conn, job=name)
        conn.commit()
        headers = {"X-Auth-Token":"test-only"}
        path = "/dispatch/plugins/next?device=lite&timeout=0"
        assert client.get(path, headers=headers).status_code == 403
        headers["X-Update-Key"] = "k"*32
        task = client.get(path, headers=headers).json()
        assert task["job"] == job
        assert client.post("/dispatch/ack", headers=headers, json={
            "task_id":task["task_id"], "run_id":task["run_id"], "ok":True}).is_success
        assert client.get(path, headers=headers).status_code == 204
        assert client.get("/dispatch/next?device_id=full&timeout=0", headers=headers).json()["job"] == "builtin"


def test_detached_package(tmp_path):
    folder = tmp_path / "lite"
    with ZipFile(_build(tmp_path)) as archive:
        assert not any(n.startswith(("apps/", "taskhub_server/", "applications/")) or n.endswith(".env")
                       for n in archive.namelist())
        archive.extractall(folder)
    key = Ed25519PrivateKey.generate()
    (folder / "deploy/publisher.pem").write_bytes(key.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    private = tmp_path / "test.pem"
    private.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    pack = pkg.build(Path(__file__).resolve().parents[1] / "applications/order_summary", tmp_path)
    signed = runtime.sign(pack, private, tmp_path / "signed")
    # -I 排除仓库与用户路径，入口和运行库必须全部来自解压后的独立目录。
    script = """
import os, sys
sys.path.insert(0, os.getcwd())
import executor
os.environ["ENLING_PLUGIN_HOME"] = os.path.abspath("installed")
os.environ["ENLING_PLUGIN_PUBLIC_KEY"] = os.path.abspath("deploy/publisher.pem")
data = open(sys.argv[1], "rb").read()
pkg = executor.pkg
meta = pkg.install(sys.argv[1], pkg.digest(data))
class Hub:
    def renew_dispatch_lease(self, *args):
        return {"renewed":True}
    def ack_dispatch_task(self, task, **kwargs):
        assert kwargs["ok"] and kwargs["result"]["total_cents"] == 35
        self.done = True
hub = Hub()
executor._run(hub, dict(task_id="example", run_id="run", job=meta["id"], payload={"amounts":[12,23]}))
assert hub.done
"""
    subprocess.run([sys.executable, "-I", "-X", "utf8", "-c", script, str(signed)],
                   cwd=folder, check=True, timeout=35)
