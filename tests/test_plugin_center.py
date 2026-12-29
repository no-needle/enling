from pathlib import Path
import enling_plugins as pkg
from fastapi.testclient import TestClient
from taskhub_server.market_server import app


def test_market_boundary(monkeypatch):
    monkeypatch.delenv("ENLING_MARKET_GRANTS", raising=False)
    client = TestClient(app)
    assert client.get("/api/plugins/market/catalog").status_code == 403
    assert client.get("/api/plugins/market/forms/plugin_demo").status_code == 404
    assert client.post("/api/admin/plugins/publish").status_code == 404


def test_image_order(tmp_path,monkeypatch):
    monkeypatch.setenv("ENLING_PLUGIN_HOME",str(tmp_path/"worker"))
    pack=pkg.build(Path(__file__).resolve().parents[1]/"applications/tmall_image_order",tmp_path)
    meta=pkg.install(str(pack),pkg.digest(pack.read_bytes()))
    result=pkg.execute(meta["id"], {"paths":"10.jpg,5.jpg,3.jpg,01.jpg,4.jpg,2.jpg"})
    assert result["selected"]==["01.jpg","2.jpg","3.jpg","4.jpg","5.jpg"]
    assert result["excluded"]==["10.jpg"]
