"""使用临时企业库与真实路由验证插件分发，不连接生产环境。"""
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
import enling_plugins as pkg
from scheduler.plugin_agent import PluginAgent
from taskhub_server.app.routers import plugins as api


@pytest.fixture
def site(tmp_path, monkeypatch):
    # 每个测试使用临时发布密钥，真实验证同步设备的信任策略。
    from cryptography.hazmat.primitives import serialization as fmt  # 将测试密钥写为 PEM。
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # 生成临时密钥对。
    key = Ed25519PrivateKey.generate()
    private, public = tmp_path / "test.key", tmp_path / "test.pem"
    private.write_bytes(key.private_bytes(fmt.Encoding.PEM, fmt.PrivateFormat.PKCS8, fmt.NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(fmt.Encoding.PEM, fmt.PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setenv("ENLING_PLUGIN_PUBLIC_KEY", str(public))
    build = pkg.build
    monkeypatch.setattr(pkg, "build", lambda folder, out: pkg.runtime.sign(build(folder, out), private, out / "signed"))
    monkeypatch.setenv("ENLING_MARKET_DIR", str(tmp_path / "market"))
    monkeypatch.setenv("ENLING_PLUGIN_HOME", str(tmp_path / "worker"))
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS", json.dumps({"a":"a"*32,"b":"b"*32}))
    monkeypatch.setenv("ENLING_MARKET_GRANTS", json.dumps({
        "one":{"key":"1"*32,"apps":["plugin_order_summary"]},
        "two":{"key":"2"*32,"apps":[]}}))
    app = FastAPI()
    for router in (api.admin, api.market, api.worker):
        app.include_router(router)
    client = TestClient(app)
    assert client.get("/api/admin/plugins").status_code in (401,403)
    app.dependency_overrides[api.require_update_admin] = lambda: True
    app.dependency_overrides[api.require_token] = lambda: True
    path = pkg.build(Path(__file__).resolve().parents[1]/"applications/order_summary", tmp_path)
    data = path.read_bytes()
    assert client.post("/api/admin/plugins/publish",content=b"bad").status_code==400
    result = client.post("/api/admin/plugins/publish",content=data)
    assert result.json()["sha"] == pkg.digest(data)
    return client, pkg.digest(data)


def test_enterprise(site):
    client, sha = site
    for key, expected in [("1",200), ("2",403), ("3",403)]:
        r = client.get("/api/plugins/market/download", params={"sha":sha},
                       headers={"X-Enterprise-Key":key*32})
        assert r.status_code == expected


def test_device(site, monkeypatch):
    client, sha = site
    assert client.post("/api/admin/plugins/assign",json={"sha":sha,"device":"a"}).is_success
    route = "/api/plugins/device/"
    for device,key in [("a","b"),("b","b")]:
        r = client.get(route+"download",params={"device":device,"sha":sha},headers={"X-Update-Key":key*32})
        assert r.status_code in (403,404)
    monkeypatch.setenv("ENLING_PLUGIN_SYNC","1")
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEY","a"*32)
    agent = PluginAgent(SimpleNamespace(), "a")
    def call(path, **params):
        r = client.request("POST" if path=="report" else "GET",route+path,
                           params=dict(device="a",**params),headers={"X-Update-Key":"a"*32})
        assert r.is_success
        return r.content if path=="download" else r.json()
    agent.call = call
    agent.poll()
    assert client.get("/api/admin/plugins").json()["targets"][0]["state"]=="已安装"
    assert pkg.execute("plugin_order_summary", {"amounts":[12,23]})["total_cents"]==35


def test_dependency(tmp_path,monkeypatch):
    monkeypatch.setenv("ENLING_PLUGIN_HOME",str(tmp_path/"installed"))
    src = tmp_path/"src"
    (src/"vendor").mkdir(parents=True)
    (src/"vendor"/"calculator.py").write_text("number=42")
    (src/"manifest.json").write_text(json.dumps(dict(api=1,id="plugin_calc",entry="main:run",version="1.0.0")))
    (src/"main.py").write_text("from calculator import number\ndef run(ctx): return dict(ok=True,value=number)")
    path=pkg.build(src,tmp_path)
    pkg.install(str(path),pkg.digest(path.read_bytes()))
    assert pkg.execute("plugin_calc",{})["value"]==42


def test_suite_worker_sync(site, tmp_path, monkeypatch):
    """只替换网络传输，真实执行套件的两个包下载、激活和进程隔离运行。"""
    client, sha = site
    path = pkg.build(Path(__file__).resolve().parents[1] / "applications/tmall_image_order", tmp_path)
    other = client.post("/api/admin/plugins/publish", content=path.read_bytes()).json()["sha"]
    url = "/api/admin/plugins/suites"
    manifest = {"name": "设备联调", "version": "1.0.0", "templates": [
        {"name": "双应用", "steps": [{"sha": sha}, {"sha": other}]}]}
    digest = client.post(url, json=manifest).json()["digest"]
    assert client.post(f"{url}/{digest}/install?device=a").json()["assigned"] == 2
    monkeypatch.setenv("ENLING_PLUGIN_SYNC", "1")
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEY", "a"*32)
    agent = PluginAgent(SimpleNamespace(), "a")
    downloads = []

    def call(path, **params):
        response = client.request("POST" if path == "report" else "GET", "/api/plugins/device/" + path,
                                  params=dict(device="a", **params), headers={"X-Update-Key": "a"*32})
        response.raise_for_status()
        if path == "download":
            downloads.append(params["sha"])
            return response.content
        return response.json()

    agent.call = call
    agent.poll()
    assert {r["sha"] for r in api.ready("a")} == {sha, other}
    assert pkg.execute("plugin_order_summary", {"amounts": [12, 23]})["total_cents"] == 35
    assert pkg.execute("plugin_tmall_image_order", {"paths": "12.jpg,3.jpg"})["selected"][0] == "3.jpg"
    # 再次轮询会复核签名与摘要，不重复下载已存在的同一版本。
    agent.next_check = 0
    agent.poll()
    assert len(downloads) == 2


def test_signed_application_and_configuration(site, tmp_path, monkeypatch):
    """完整 Worker 只能下载分配给本设备的签名版本，应用配置不含凭据。"""
    from enling_adk.scaffold import _create
    from enling_adk.builder import _build
    from scheduler import application_agent
    client, _ = site
    app = _create(tmp_path, "release_probe", standalone=True)
    archive = _build(app / "app.json", tmp_path / "out")
    url = "/api/admin/plugins/artifacts"
    assert client.post(url, content=archive.read_bytes()).status_code == 400
    data = pkg.runtime.sign(archive, tmp_path / "test.key", tmp_path / "signed").read_bytes()
    response = client.post(url, content=data)
    assert response.is_success, response.text
    sha = response.json()["sha"]
    target = {"device": "a", "sha": sha, "profile": "custom"}
    assert client.put(url + "/target", json=target).is_success
    assert client.put(url + "/target", json={**target, "profile": "../b"}).status_code == 422
    endpoint = "/api/plugins/device/applications"
    item, = client.get(endpoint, params={"device":"a"}, headers={"X-Update-Key":"a"*32}).json()
    assert client.get(endpoint + "/download", params={"device":"b", "sha":sha},
                      headers={"X-Update-Key":"b"*32}).status_code == 404
    monkeypatch.setenv("TASKHUB_RUNTIME_ROOT", str(tmp_path))
    base = tmp_path / "runtime/applications/release_probe"
    (base / "profiles/custom").mkdir(parents=True)
    monkeypatch.setattr(application_agent, "_stage", lambda path, **kw: ("release_probe", "1.0.0"))
    monkeypatch.setattr(application_agent, "_activate", lambda *args: None)
    application_agent._sync_application(SimpleNamespace(call=lambda *args, **kw: data), item)
    assert (base / "bindings/1.0.0").read_text("utf8") == "custom"
