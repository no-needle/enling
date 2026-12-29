"""授权全生命周期与跨企业隔离。"""
from fastapi.testclient import TestClient
from pathlib import Path
from taskhub_server import market_ops as ops
from taskhub_server.distribution import publish, pkg, database


def test_access(tmp_path, monkeypatch):
    monkeypatch.setenv("ENLING_MARKET_DIR",str(tmp_path))
    monkeypatch.setenv("ENLING_OPS_TOKEN","x"*48)
    c = TestClient(ops.app)
    assert c.get("/inventory").status_code==403
    c.headers["X-Service-Token"]="x"*48
    package=pkg.build(Path(__file__).resolve().parents[1]/"applications/order_summary",tmp_path)
    data=package.read_bytes()
    sha=publish(data)["sha"]
    assert c.post("/publish",content=data).status_code==503
    def grant(days):
        return c.post("/grant",json=dict(account="a",plugin="plugin_order_summary",days=days))
    assert grant(7).is_success
    assert len(c.get("/inventory").json()["grants"])==1
    assert c.get("/catalog?account=a").json()[0]["sha"]==sha
    url="/download?sha="+sha+"&account="
    assert c.get(url+"a").content==data
    assert c.get(url+"b").status_code==403
    with database() as db:
        db.execute("UPDATE app_access SET expires=1")
    assert c.get(url+"a").status_code==403
    assert grant(0).is_success
    assert c.get(url+"a").is_success
    assert grant(-1).is_success
    assert not c.get("/catalog?account=a").json()
    assert c.get(url+"a").status_code==403
