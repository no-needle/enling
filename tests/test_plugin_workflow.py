"""使用临时调度库验证跨设备汇合、失败续跑以及工作流的事务边界。"""
# FastAPI 的内存客户端经过真实的鉴权和请求校验，不启动外部服务。
from fastapi.testclient import TestClient

from taskhub_server.app import store, task_logs
from taskhub_server.app.main import create_app
from taskhub_server.app.routers import plugins


def test_workflow(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_TOKEN", "test-only")
    monkeypatch.setattr(task_logs, "cleanup_local", lambda: None)
    job = "plugin_demo"
    # 只替换设备安装回执，任务领取仍经过正式的版本过滤与设备路由。
    monkeypatch.setattr(plugins, "ready", lambda device=None: [
        dict(id=job, device=d, version="1.0.0") for d in ("left", "right") if not device or device == d
    ])
    with TestClient(create_app(db_path=tmp_path / "workflow.sqlite")) as client:
        conn = client.app.state.db.conn
        store.create_app(conn, job_name=job)
        conn.commit()
        url = "/api/admin/dispatch/workflows"
        headers = {"X-Auth-Token": "test-only"}
        steps = [dict(job=job, payload={"_plugin_version": "1.0.0"}, device=d, after=a)
                 for d, a in [("left", []), ("right", []), ("left", [1, 2]), ("right", [3])]]
        plan = dict(name="并行后串行", steps=steps)
        assert client.post(url, json=plan).status_code in (401, 403)
        steps[-1]["after"] = [4]
        assert client.post(url, json=plan, headers=headers).status_code == 400
        assert not conn.execute("SELECT 1 FROM workflow_members").fetchone()
        assert not conn.execute("SELECT 1 FROM dispatch_tasks").fetchone()
        steps[-1]["after"] = [3]
        steps[-1]["payload"]["_plugin_version"] = "2.0.0"
        assert client.post(url, json=plan, headers=headers).status_code == 409
        steps[-1]["payload"]["_plugin_version"] = "1.0.0"
        created = client.post(url, json=plan, headers=headers).json()
        a, b, c, d = created["task_ids"]

        def finish(task, ok=True):
            return store.ack_dispatch_task(conn, task["task_id"], ok=ok, run_id=task["run_id"])

        first = store.take_dispatch_task(conn, device_id="left")
        assert first["task_id"] == a
        finish(first)
        finish(first)
        assert not store.take_dispatch_task(conn, device_id="left")
        assert store.requeue_dispatch_by_id(conn, a)["status"] == store.STATUS_OK
        assert store.run_now_dispatch(conn, c)["status"] == store.STATUS_WAIT_UPSTREAM
        assert not store.delete_dispatch(conn, c)
        conn.commit()
        second = store.take_dispatch_task(conn, device_id="right")
        finish(second, False)
        assert not store.take_dispatch_task(conn, device_id="left")
        batch = "/api/admin/dispatch-tasks/batch"
        retry = client.post(batch, headers=headers, json=dict(action="resume",workflow_id=created["workflow_id"]))
        assert retry.status_code == 200, retry.text
        resumed = store.take_dispatch_task(conn, device_id="right")
        assert resumed["task_id"] == b
        finish(second)
        assert not store.take_dispatch_task(conn, device_id="left")
        finish(resumed)
        third = store.take_dispatch_task(conn, device_id="left")
        assert third["task_id"] == c
        finish(third)
        last = store.take_dispatch_task(conn, device_id="right")
        assert last["task_id"] == d
        finish(last)
        listed = client.get("/api/admin/dispatch-tasks", headers=headers,
                            params={"grouped": True, "workflow": created["workflow_id"]}).json()
        assert listed["total"] == 1
        assert [r["payload"]["_dag"]["number"] for r in listed["items"]] == [1, 2, 3, 4]
        another = client.post(url, json=plan, headers=headers).json()
        assert another["workflow_id"] != created["workflow_id"]
        action = {"action": "cancel", "workflow_id": another["workflow_id"]}
        assert client.post(batch, headers=headers, json=action).status_code == 200
        assert not store.take_dispatch_task(conn, device_id="left")
        assert not store.take_dispatch_task(conn, device_id="right")
        assert store.run_now_dispatch(conn, another["task_ids"][0])["status"] != store.STATUS_QUEUED
        conn.commit()
        action["action"] = "delete"
        assert client.post(batch, headers=headers, json=action).status_code == 200
        assert not store.get_dispatch_by_id(conn, another["task_ids"][0])
        assert store.get_dispatch_by_id(conn, d)["status"] == store.STATUS_OK
