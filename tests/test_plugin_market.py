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
    path = pkg.build(Path(__file__).resolve().parents[1]/"plugins/order_summary", tmp_path)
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
    path = pkg.build(Path(__file__).resolve().parents[1] / "plugins/tmall_image_order", tmp_path)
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
