"""使用临时企业库验证套件发布、冲突回滚、设备回执和模板创建的完整链路。"""
# json 生成测试设备映射。pathlib 用于定位两个无外部依赖的示例插件。
import json
from pathlib import Path

# FastAPI 测试客户端在进程内发送请求，不使用生产网络和登录信息。
from fastapi.testclient import TestClient

import enling_plugins as pkg
from taskhub_server.app import store, task_logs
from taskhub_server.app.main import create_app
from taskhub_server.app.routers import plugins


def test_suite_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("ENLING_MARKET_DIR", str(tmp_path / "market"))
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS", json.dumps({"box":"a"*32}))
    monkeypatch.setenv("TASKHUB_TOKEN", "test-only")
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    root = Path(__file__).resolve().parents[1] / "applications"
    first, second = [plugins.publish(pkg.build(root / job, tmp_path).read_bytes())["sha"]
                     for job in ("order_summary", "tmall_image_order")]
    url = "/api/admin/plugins/suites"
    headers = {"X-Auth-Token": "test-only"}
    steps = [{"sha": first}, {"sha": second, "after": [1]}]
    suite = {"name": "运营套件", "version": "1.0.0", "templates": [{"name": "串行", "steps": steps}]}
    with TestClient(create_app(db_path=tmp_path / "suite.sqlite")) as client:
        # 网关共享口令可以调度，不能发布或安装软件。仅在通过权限断言后模拟管理员。
        assert client.post(url, headers=headers, json=suite).status_code == 403
        client.app.dependency_overrides[plugins.require_update_admin] = lambda: True
        steps[1]["after"] = [2]
        assert client.post(url, json=suite).status_code == 400
        steps[1]["after"] = [1]
        steps[0]["payload"] = {}
        assert client.post(url, json=suite).status_code == 422
        del steps[0]["payload"]
        suite["templates"].append({"name":"并行","steps":[{"sha":first},{"sha":second}]})
        digest = client.post(url, json=suite).json()["digest"]
        assert client.post(url, json=suite).json()["digest"] == digest
        assert len(client.get(url).json()) == 1
        suite["templates"][0]["name"] = "修改"
        assert client.post(url, json=suite).status_code == 409
        install = f"{url}/{digest}/install?device=box"
        register = f"{url}/{digest}/register?device=box"
        # 第二个依赖冲突时，第一个目标也必须回滚。
        with plugins.database() as db:
            db.execute("INSERT INTO targets VALUES(?,?,?,?)", ("box","plugin_tmall_image_order","old","已安装"))
        assert client.post(install).status_code == 409
        with plugins.database() as db:
            assert db.execute("SELECT COUNT(*) FROM targets").fetchone()[0] == 1
            db.execute("DELETE FROM targets")
        assert client.post(install).json()["assigned"] == 2
        assert client.post(install).json()["assigned"] == 0
        plugins.report(first, True, "box")
        plugins.report(second, False, "box")
        assert client.post(register, headers=headers).status_code == 409
        assert client.post(install).json()["assigned"] == 1
        plugins.report(second, True, "box")
        assert client.post(register, headers=headers).json()["created"] == 2
        assert client.post(register, headers=headers).json()["created"] == 0
        templates = client.get("/api/plugins/market/forms/templates/list", headers=headers).json()
        assert len(templates) == 2
        plan = {"name": "试跑", "template": templates[0]["key"], "steps": [
            {"job": s["job"], "payload": {"_plugin_version": s["version"]}, "after": s["after"]}
            for s in templates[0]["steps"]]}
        route = "/api/admin/dispatch/workflows"
        plan["steps"][1]["after"] = []
        assert client.post(route, headers=headers, json=plan).status_code == 409
        plan["steps"][1]["after"] = [1]
        result = client.post(route, headers=headers, json=plan).json()
        task = store.get_dispatch_by_id(client.app.state.db.conn, result["task_ids"][1])
        assert task["status"] == store.STATUS_WAIT_UPSTREAM
        assert task["payload"]["_dag"]["template"] == plan["template"]
