from pathlib import Path
import sqlite3
import json
import enling_plugins as pkg
from taskhub_server.app import db, store
from taskhub_server.app.routers import plugins as api


def test_version_and_device_matching(tmp_path, monkeypatch):
    monkeypatch.setenv("ENLING_MARKET_DIR",str(tmp_path))
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS",json.dumps({"box-a":"a"*32,"box-b":"b"*32}))
    pack=pkg.build(Path(__file__).resolve().parents[1]/"applications/order_summary",tmp_path)
    sha=api.publish(pack.read_bytes())["sha"]
    api.assign(api.Assignment(device="box-a",sha=sha))
    conn=sqlite3.connect(":memory:")
    conn.row_factory=sqlite3.Row
    db.init_schema(conn)
    name="plugin_order_summary"
    store.create_app(conn,job_name=name)
    store.create_app(conn,job_name="normal_job")
    for version in ("2.0.0","1.1.0"):
        store.create_dispatch_task(conn,job=name,payload={"_plugin_version":version})
    store.create_dispatch_task(conn,job="normal_job")
    conn.commit()
    assert store.take_dispatch_task(conn,device_id="box-a")["job"]=="normal_job"
    assert not store.take_dispatch_task(conn,device_id="box-a")
    api.report(sha,True,"box-a")
    assert api.forms(name)[0]["fields"][0]["key"]=="amounts"
    assert not store.take_dispatch_task(conn,device_id="box-b")
    with api.database() as market:
        market.execute("UPDATE receipts SET seen=0")
    assert not store.take_dispatch_task(conn,device_id="box-a")
    api.report(sha,True,"box-a")
    task=store.take_dispatch_task(conn,device_id="box-a")
    assert task["payload"]["_plugin_version"]=="1.1.0"
