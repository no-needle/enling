"""用独立内存库检查任务关键词跨层级、跨页和组合筛选。"""

# sqlite3 在本地模拟调度库，不读取实际任务数据。
import sqlite3

from taskhub_server.app import db, store


def test_dispatch_payload_search():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    db.init_schema(conn)
    for source in ({"source": {"record_id": "recExample"}}, {"task_param": [{"记录id": "recExample"}]}, {"record_id": "recOther"}):
        store.create_dispatch_task(conn, job="demo", payload=source)
    first, total = store.list_dispatch_tasks(conn, q=" recexample ", limit=1)
    second, count = store.list_dispatch_tasks(conn, q="recEx", offset=1, limit=1)
    assert total == count == 2
    assert first[0]["task_id"] != second[0]["task_id"]
    assert store.list_dispatch_tasks(conn, q="记录id")[1] == 1
    assert store.list_dispatch_tasks(conn, q="recExample", job="other")[1] == 0
    assert store.list_dispatch_tasks(conn, q="rec%")[1] == 0
