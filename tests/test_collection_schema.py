"""离线验证采集库的快照选择逻辑，直接执行建表脚本中的视图查询。"""

import sqlite3  # 内存数据库隔离测试，避免接触生产采集数据。
from pathlib import Path  # 从仓库定位实际部署的 SQL。


def test_latest_snapshot_is_scoped_and_includes_empty_batches():
    sql = (Path(__file__).resolve().parents[1] / "common/collection/sql/schema.sql").read_text(encoding="utf-8-sig")
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE collect_batches(id INTEGER PRIMARY KEY, batch_id, platform, data_type,
            scope_key, start_date, end_date, status, collect_mode);
        CREATE TABLE collect_data(batch_id, business_date, data);
        INSERT INTO collect_batches VALUES
            (1,'first','kwai','video','shop',1,3,'complete','snapshot'),
            (2,'empty','kwai','video','shop',1,1,'complete','snapshot'),
            (3,'new','kwai','video','shop',2,2,'complete','snapshot'),
            (4,'failed','kwai','video','shop',1,3,'failed','snapshot'),
            (5,'running','kwai','video','shop',1,3,'running','snapshot'),
            (6,'delta','kwai','video','shop',1,3,'complete','incremental'),
            (7,'other','kwai','video','another',1,3,'complete','snapshot'),
            (8,'bi','bi','video','shop',1,3,'complete','snapshot'),
            (9,'order','kwai','order','shop',1,3,'complete','snapshot');
        INSERT INTO collect_data VALUES ('first',1,'{}'),('first',2,'{}'),('first',3,'[]'),
            ('new',2,'[1]'),('failed',2,'{}'),('running',2,'{}'),('delta',3,'{}');
    """)
    db.execute("CREATE VIEW collect_latest AS " + sql.split("CREATE OR REPLACE VIEW collect_latest AS")[1])
    assert db.execute("SELECT * FROM collect_latest ORDER BY business_date").fetchall() == [
        ("new", 2, "[1]"), ("first", 3, "[]")]
    db.close()
