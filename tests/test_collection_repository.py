"""离线运行统一采集事务和快手拆页流程。SQLite 仅模拟数据约束，不验证 MySQL 行锁。"""

import json  # 检查数据库中保留的嵌套值。
import re  # 仅替换测试环境不支持的 MySQL 建表语法。
import sqlite3  # 用内存表执行仓储实际发出的读写语句。
from contextlib import contextmanager  # 模拟生产连接退出时的事务边界。
from datetime import date  # 固定业务日期，避免依赖运行时间。
from pathlib import Path  # 与生产共用部署脚本，防止表字段漂移。

import pytest  # 注入数据库与快手接口替身，验证异常分支。

from taskhub_collection.repository import read_latest, save_records
from domains.kwai_video import repository as repo
from applications.kwaixiaodian_video_collect.src.workflow import save_batch
from applications.kwaixiaodian_video_page.src.workflow import _save_page

DAY = date(2026, 1, 1)


class _Cursor(sqlite3.Cursor):
    @staticmethod
    def _params(args):
        return tuple(v.isoformat() if isinstance(v, date) else v for v in args)

    def execute(self, sql, args=()):
        return super().execute(sql.replace("%s", "?").replace(" FOR UPDATE", ""), self._params(args))

    def executemany(self, sql, args):
        sql = sql.replace("ON DUPLICATE KEY UPDATE", "ON CONFLICT DO UPDATE SET")
        sql = re.sub(r"VALUES\((\w+)\)", r"excluded.\1", sql)
        return super().executemany(sql.replace("%s", "?"), map(self._params, args))


@pytest.fixture
def db(monkeypatch):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.create_function("NOW", 0, lambda: "2026-01-01")
    sql = (Path(__file__).resolve().parents[1] / "sdks/collection/src/taskhub_collection/sql/schema.sql").read_text(encoding="utf-8-sig")
    sql = sql[sql.index("CREATE TABLE IF NOT EXISTS collect_batches"):]
    sql = re.sub(r" ENGINE=.*?;", ";", sql)
    sql = re.sub(r"INDEX \w+\([^)]*\),?", "", sql)
    sql = re.sub(r"UNIQUE KEY \w+", "UNIQUE", sql)
    sql = re.sub(r",\s*\);", ");", sql)
    sql = sql.replace("BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY")
    sql = sql.replace("CURRENT_TIMESTAMP(3)", "CURRENT_TIMESTAMP").replace(" ON UPDATE CURRENT_TIMESTAMP", "")
    sql = sql.replace("CREATE OR REPLACE VIEW", "CREATE VIEW").replace("'OBJECT','ARRAY'", "'object','array'")
    conn.executescript(sql)
    # 模拟生产初始化时登记来源，故意只登记一个版本以覆盖未登记场景。
    conn.execute("CREATE TABLE collect_schemas(platform TEXT,data_type TEXT,schema_version INTEGER,schema_json TEXT)")
    conn.executemany("INSERT INTO collect_schemas VALUES(?,?,?,?)", [
        ("bi", "report", 1, json.dumps({"type": "array"})),
        ("kwaixiaodian", "video", 1, json.dumps({"type": "object"})),
    ])
    conn.commit()
    cur = conn.cursor(factory=_Cursor)

    class Client:
        @contextmanager
        def connection(self):
            with conn:
                yield conn, cur

    monkeypatch.setenv("MYSQL_COLLECTION_DATABASE", "test")
    monkeypatch.setattr(repo, "MysqlClient", lambda **kwargs: Client())
    monkeypatch.setattr(repo, "ensure_lease", lambda: None)
    yield cur
    conn.close()


def test_generic_array_and_duplicate(db):
    db.execute("INSERT INTO collect_batches(batch_id,job_name,platform,data_type,scope_key,start_date,end_date)"
               " VALUES('a','job','bi','report','scope',%s,%s)", (DAY, DAY))
    args = dict(platform="bi", data_type="report", scope_key="scope", business_date=DAY)
    records = [({"id": "001"}, [{"金额": 3}, 4])]
    for _ in range(2):
        assert save_records(db, "a", "first", records, **args) == 1
    assert json.loads(db.execute("SELECT data FROM collect_data").fetchone()[0]) == records[0][1]
    assert db.execute("SELECT actual_count FROM collect_batches").fetchone()[0] == 1
    with pytest.raises(ValueError, match="未登记"):
        save_records(db, "a", "first", records, schema_version=999, **args)
    for changed in ([], [({"id": "001"}, [4])]):
        with pytest.raises(ValueError, match="回执不一致"):
            save_records(db, "a", "first", changed, **args)
    with pytest.raises(sqlite3.IntegrityError):
        save_records(db, "a", "second", records, **args)


def test_kwai_pages_and_empty_snapshot(db, monkeypatch):
    from kwaixiaodian.collect import pipeline
    info = {"shop_key": "shop"}
    rows = [{"视频ID": str(n), "商品ID": "1"} for n in range(3)]
    monkeypatch.setenv("KWAI_PAGE_SIZE", "2")
    monkeypatch.setattr(repo, "read_page", lambda client, day, number, size, *args:
                        (len(rows), rows[(number-1)*size:number*size]))
    monkeypatch.setattr(pipeline, "_fetch", lambda info, days, log, reader, **kw:
                        [(day, reader(None, day)) for day in days])
    result = save_batch(info, [DAY], "task", None, paginate=True)
    payload = dict(shop_info=info, batch_id=result["batch_id"], item=result["items"][0], item_count=1)
    with pytest.raises(ValueError, match="未完成"):
        repo.read_snapshots(db, "shop", payload, False)
    with pytest.raises(ValueError, match="计划"):
        _save_page(dict(payload, item=dict(payload["item"], size=3)), None)
    # 模拟翻页漂移，重复记录必须回滚，重试成功后清除失败计数。
    last = rows[-1]
    rows[-1] = rows[0]
    with pytest.raises(sqlite3.IntegrityError):
        _save_page(payload, None)
    assert db.execute("SELECT failed_parts FROM collect_batches").fetchone()[0] == 1
    rows[-1] = last
    _save_page(payload, None)
    assert db.execute("SELECT failed_parts FROM collect_batches").fetchone()[0] == 0
    assert _save_page(payload, None)["total"] == 1
    assert repo.read_snapshots(db, "shop", payload, False) == rows
    assert read_latest(db, platform="bi", data_type="video", scope_key="shop") == []
    rows.clear()
    save_batch(info, [DAY], "task", None, paginate=True)
    assert repo.read_snapshots(db, "shop", payload, False) == []


def test_sync_reservation_and_reconciliation(db, monkeypatch):
    from domains.kwai_sync.sync import _confirm_visible, _record_sync, _reserve_creates, _write_key
    monkeypatch.setenv("MYSQL_DATABASE", "legacy")
    db.executescript("""
        ATTACH ':memory:' AS information_schema;
        ATTACH ':memory:' AS legacy;
        CREATE TABLE information_schema.tables(table_schema,table_name);
        INSERT INTO information_schema.tables VALUES('legacy','kwai_feishu_creates');
        CREATE TABLE legacy.kwai_feishu_creates(write_key PRIMARY KEY);
    """)
    row = {"fields": {"视频ID": "001", "商品ID": "002", "采集日期": 123}}
    args = (db.connection, db, "table", "shop")
    db.execute("INSERT INTO legacy.kwai_feishu_creates VALUES(%s)", (_write_key("table", "shop", row),))
    with pytest.raises(RuntimeError, match="已有发送记录"):
        _reserve_creates(*args, [row], unified=True)
    row["fields"]["视频ID"] = "003"
    _reserve_creates(*args, [row], unified=True)
    with pytest.raises(RuntimeError, match="已有发送记录"):
        _reserve_creates(*args, [row], unified=True)
    visible = dict(row, record_id="r1")
    _confirm_visible(*args, [visible])
    assert db.execute("SELECT status FROM collect_sync_records").fetchone()[0] == "complete"
    _record_sync(*args, [row], [visible], {"task_id": "task"}, False)
    assert [tuple(r) for r in db.execute("SELECT target_record_id,task_id FROM collect_sync_records")] == [("r1", "task")]


def test_order_independent_receipt_and_empty_day(db):
    """分片顺序可不同，但空分片也不得跨业务日复用。"""
    db.execute("INSERT INTO collect_batches(batch_id,job_name,platform,data_type,scope_key,start_date,end_date)"
               " VALUES('retry','job','bi','report','scope',%s,%s)", (DAY, date(2026, 1, 2)))
    args = dict(platform="bi", data_type="report", scope_key="scope", business_date=DAY)
    rows = [("x", [1]), ("y", [2])]
    assert save_records(db, "retry", "rows", rows, **args) == 2
    assert save_records(db, "retry", "rows", reversed(rows), **args) == 2
    assert save_records(db, "retry", "empty", [], **args) == 0
    assert save_records(db, "retry", "empty", [], **args) == 0
    args["business_date"] = date(2026, 1, 2)
    with pytest.raises(ValueError, match="回执不一致"):
        save_records(db, "retry", "empty", [], **args)


def test_nested_fields_and_json_types():
    """同一结构的合法整数、空值及缺字段、布尔冒充整数等反例。"""
    from taskhub_collection.repository import _validate_fields

    schema = {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "count"],
        "properties": {"id": {"type": "string", "minLength": 1}, "count": {"type": ["integer", "null"]}},
    }}
    _validate_fields([{"id": "001", "count": 0}, {"id": "002", "count": None}], schema)
    for row in ({"id": "001"}, {"id": "001", "count": True}, {"id": "", "count": 1},
                {"id": "001", "count": 1, "other": "private"}):
        with pytest.raises(ValueError, match="采集"):
            _validate_fields([row], schema)
