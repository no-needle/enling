# -*- coding: utf-8 -*-
"""边界商品总览采集的离线测试：不连接 BI、真实 MySQL 或外部下载地址。"""

# io：在内存生成 XLSX，测试结束自动释放。
from io import BytesIO
# json：核对数据库中真正保存的是 JSON 对象而非二次序列化字符串。
import json
# re：仅将生产建表 SQL 的 MySQL 专有语法转换为 SQLite 测试语法。
import re
# sqlite3：按公共仓储真实 SQL 验证事务、唯一键、失败回滚和最新视图。
import sqlite3
# contextmanager：封装与 MysqlClient.connection 相同的上下文接口。
from contextlib import contextmanager
# datetime：固定“北京时间昨日”的边界。
from datetime import datetime, timezone
# pathlib：读取生产统一采集库建表脚本。
from pathlib import Path

# openpyxl：构造与官方导出相同的 488 列双层表头测试夹具。
from openpyxl import Workbook
# pytest：参数化、异常断言与依赖注入。
import pytest

import apps.bianjie_goods_overview as overview_app
from apps.bianjie_goods_overview import _business_date
from bianjie.collect.constants import DATA_TYPE, PLATFORM, SCOPE_KEY, SHOP_LIST, report_scope
from bianjie.collect.export import (
    BianjieExportError,
    CREATE_EXPORT_PATH,
    DOWNLOAD_URL_PATH,
    LIST_EXPORT_PATH,
    OVERVIEW_PATH,
    build_export_create_payload,
    create_goods_overview_export,
    download_export_xlsx,
    fetch_goods_overview_total,
    list_export_tasks,
    wait_for_export_ready,
)
from bianjie.collect.parser import (
    EXPECTED_FIELD_KEYS,
    EXPECTED_HEADERS,
    parse_goods_overview,
)
from bianjie.collect.repository import CollectionStore
from common.collection.repository import read_latest


class _Cursor(sqlite3.Cursor):
    """把公共仓储的 pyformat 占位符映射为 SQLite 参数。"""

    @staticmethod
    def _params(args):
        return tuple(value.isoformat() if hasattr(value, "isoformat") else value for value in args)

    def execute(self, sql, args=()):
        return super().execute(sql.replace("%s", "?").replace(" FOR UPDATE", ""), self._params(args))

    def executemany(self, sql, args):
        return super().executemany(sql.replace("%s", "?"), map(self._params, args))


class _Db:
    """测试替身：一个连接、一个游标，接口与 MysqlClient 子集一致。"""

    def __init__(self, conn, cur):
        self.conn = conn
        self.cur = cur

    @contextmanager
    def connection(self):
        with self.conn:
            yield self.conn, self.cur


@pytest.fixture
def memory_db():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    # NOW() 是 MySQL 函数；测试只需返回固定文本以核实完成时间被写入。
    conn.create_function("NOW", 0, lambda: "2026-12-27 18:00:00")
    conn.executescript(
        "CREATE TABLE collect_schemas("
        "id INTEGER PRIMARY KEY, platform TEXT NOT NULL, data_type TEXT NOT NULL, "
        "schema_version INTEGER NOT NULL, description TEXT NOT NULL, schema_json TEXT NOT NULL, "
        "UNIQUE(platform,data_type,schema_version));"
    )
    sql_path = Path(__file__).resolve().parents[1] / "common/collection/sql/schema.sql"
    sql = sql_path.read_text(encoding="utf-8-sig")
    sql = sql[sql.index("CREATE TABLE IF NOT EXISTS collect_batches") :]
    sql = re.sub(r" ENGINE=.*?;", ";", sql)
    sql = re.sub(r"INDEX \w+\([^)]*\),?", "", sql)
    sql = re.sub(r"UNIQUE KEY \w+", "UNIQUE", sql)
    sql = re.sub(r",\s*\);", ");", sql)
    sql = sql.replace("BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY")
    sql = sql.replace("CURRENT_TIMESTAMP(3)", "CURRENT_TIMESTAMP").replace(" ON UPDATE CURRENT_TIMESTAMP", "")
    sql = sql.replace("CREATE OR REPLACE VIEW", "CREATE VIEW").replace("'OBJECT','ARRAY'", "'object','array'")
    conn.executescript(sql)
    db = _Db(conn, conn.cursor(factory=_Cursor))
    yield db
    conn.close()


def _xlsx(rows: int = 2, *, overrides=None, header_change=None) -> bytes:
    """生成 488 列双层表头的官方结构近似工作簿；所有单元格均可覆盖。"""

    workbook = Workbook()
    sheet = workbook.active
    first = list(EXPECTED_HEADERS)
    second = list(EXPECTED_HEADERS)
    if header_change:
        index, value = header_change
        second[index] = value
    sheet.append(first)
    sheet.append(second)
    for row_number in range(rows):
        product_id = f"P{row_number:04d}"
        values = ["原始值"] * len(EXPECTED_HEADERS)
        values[0] = product_id
        values[1] = f"测试商品{row_number}"
        values[4] = "拼多多"
        values[5] = "测试店铺"
        values[EXPECTED_HEADERS.index("商品id") if EXPECTED_HEADERS.count("商品id") == 1 else 141] = product_id
        # 上面索引选择仅用于真实工作簿的重复商品id列；本测试表头用有效名，故按字段键定位。
        duplicate_index = EXPECTED_FIELD_KEYS.index("EL_商品id")
        values[duplicate_index] = product_id
        for index, value in (overrides or {}).get(row_number, {}).items():
            values[index] = value
        sheet.append(values)
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def _record(key: str, value: str = "") -> tuple[list[str], dict]:
    return [key, "测试店铺", "P" + key], {"product_id": key, "value": value}


def test_parse_full_export_shape_and_keep_long_ids():
    blob = _xlsx(
        2,
        overrides={
            0: {0: "1037743607616", 141: "1037743607616", 7: 2006.5, 8: "--"},
            1: {0: "00123", 141: "00123", 7: None, 8: "16491"},
        },
    )
    records = parse_goods_overview(blob, expected_count=2)
    assert len(records) == 2
    first_key, first = records[0]
    assert first_key == ["拼多多", "测试店铺", "1037743607616"]
    assert first["product_id"] == "1037743607616"
    assert first["fields"]["A_商品id"] == first["fields"]["EL_商品id"] == "1037743607616"
    assert first["fields"]["H_支付金额(支付)" if "H_支付金额(支付)" in EXPECTED_FIELD_KEYS else EXPECTED_FIELD_KEYS[7]] == 2006.5
    assert len(first["fields"]) == 488
    assert records[1][1]["product_id"] == "00123"


@pytest.mark.parametrize(
    ("factory", "message"),
    [
        (lambda: _xlsx(2, header_change=(0, "新字段")), "表头与 Schema v1 不一致"),
        (lambda: _xlsx(2, overrides={1: {0: "P0000", 141: "P0000"}}), "重复业务键"),
        (lambda: _xlsx(2, overrides={0: {0: None, 141: None}}), "商品ID为空"),
        (lambda: _xlsx(1), "与接口 total .* 不一致"),
    ],
)
def test_parse_rejects_schema_drift_duplicate_and_incomplete(factory, message):
    kwargs = {"expected_count": 2} if message == "与接口 total .* 不一致" else {}
    with pytest.raises(ValueError, match=message):
        parse_goods_overview(factory(), **kwargs)


class _Response:
    def __init__(self, body, status_code=200, content=b""):
        self._body = body
        self.status_code = status_code
        self.content = content

    def json(self):
        return self._body


def test_export_payload_total_baseline_create_and_download(monkeypatch):
    calls = []

    class Client:
        def post(self, path, json=None, **kwargs):
            calls.append((path, json))
            if path == OVERVIEW_PATH:
                return _Response({"code": 0, "success": True, "data": {"total": "6287", "current": 1}})
            if path == LIST_EXPORT_PATH:
                return _Response({"code": 0, "success": True, "data": {"total": "1", "list": [{"id": "old"}]}})
            return _Response({"code": 0, "success": True, "data": None})

        def get(self, path, params=None):
            calls.append((path, params))
            return _Response({"code": 0, "success": True, "data": "https://signed.example.test/file?secret=placeholder"})

    client = Client()
    assert fetch_goods_overview_total(client, "2026-12-26") == 6287
    assert calls[-1][0] == OVERVIEW_PATH
    assert calls[-1][1]["exportMode"] == 0
    assert len(calls[-1][1]["shopList"]) == 32
    assert calls[-1][1]["shopList"][0] == {"platform": "TM", "shopId": "1860852603"}

    baseline = list_export_tasks(client, "2026-12-26")
    assert baseline == [{"id": "old"}]
    assert calls[-1][0] == LIST_EXPORT_PATH
    assert calls[-1][1]["module"] == "100"
    assert calls[-1][1]["endDate"] == "2026-12-27"

    payload = build_export_create_payload("2026-12-26", 6287)
    assert payload["exportMode"] == 1 and payload["totalCount"] == 6287
    assert not {"pageNum", "pageSize"} & payload.keys()
    create_goods_overview_export(client, "2026-12-26", 6287, previous_ids={"old"})
    assert calls[-1] == (CREATE_EXPORT_PATH, payload)
    assert len(payload["shopList"]) == 32

    monkeypatch.setattr(
        "bianjie.collect.export.requests.get",
        lambda url, timeout: _Response({}, content=b"PK\x03\x04xlsx"),
    )
    content = download_export_xlsx(client, {"id": "new", "filePath": "a.xlsx"})
    assert content == b"PK\x03\x04xlsx"
    assert calls[-1] == (DOWNLOAD_URL_PATH, {"id": "new", "filePath": "a.xlsx"})


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_wait_poll_ignores_old_ready_task_until_new_success():
    class Client:
        def __init__(self):
            self.n = 0

        def post(self, path, json=None):
            assert path == LIST_EXPORT_PATH
            status = "0" if self.n == 0 else "1"
            self.n += 1
            tasks = [
                {"id": "old", "module": "100", "fileName": "商品总览_店铺(多)_2026-12-26.xlsx", "status": "1", "filePath": "old.xlsx"},
                {"id": "new", "module": "100", "fileName": "商品总览_店铺(多)_2026-12-26.xlsx", "status": status, "filePath": "new.xlsx", "gmtCreate": "2026-12-27 18:00:00"},
            ]
            return _Response({"code": 0, "success": True, "data": {"total": str(len(tasks)), "list": tasks}})

    client = Client()
    clock = _Clock()
    task = wait_for_export_ready(
        client,
        "2026-12-26",
        previous_ids={"old"},
        timeout_seconds=10,
        poll_interval_seconds=2,
        clock=clock,
        sleep=clock.sleep,
    )
    assert task["id"] == "new"
    assert client.n == 2 and clock.now == 2


@pytest.mark.parametrize("mode", ["failed", "timeout"])
def test_wait_reports_platform_failure_or_timeout(mode):
    class Client:
        def post(self, path, json=None):
            status = "2" if mode == "failed" else "0"
            tasks = [{"id": "new", "module": "100", "fileName": "商品总览_店铺(多)_2026-12-26.xlsx", "status": status}]
            return _Response({"code": 0, "success": True, "data": {"total": "1", "list": tasks}})

    clock = _Clock()
    expected = BianjieExportError if mode == "failed" else TimeoutError
    with pytest.raises(expected):
        wait_for_export_ready(
            Client(),
            "2026-12-26",
            previous_ids=set(),
            timeout_seconds=4,
            poll_interval_seconds=2,
            clock=clock,
            sleep=clock.sleep,
        )


def test_invalid_download_is_not_written(monkeypatch):
    class Client:
        def get(self, path, params=None):
            return _Response({"code": 0, "success": True, "data": "https://signed.example.test/file"})

    monkeypatch.setattr("bianjie.collect.export.requests.get", lambda url, timeout: _Response({}, content=b"<html>"))
    with pytest.raises(BianjieExportError, match="XLSX"):
        download_export_xlsx(Client(), {"id": "x", "filePath": "placeholder.xlsx"})


def test_collection_store_splits_then_new_snapshot_and_empty(memory_db):
    store = CollectionStore(memory_db)
    rows = [_record(f"{n:03d}", f"v{n}") for n in range(5)]
    first = store.save_snapshot(
        rows,
        business_date="2026-12-26",
        chunk_size=2,
        task_id="task-1",
        device_id="device-test",
        run_id="run-1",
    )
    assert first["count"] == 5 and first["total_parts"] == 3 and first["reused_complete"] is False
    batch = memory_db.conn.execute("SELECT * FROM collect_batches WHERE batch_id=?", (first["batch_id"],)).fetchone()
    assert (batch["status"], batch["actual_count"], batch["expected_count"], batch["success_parts"], batch["failed_parts"]) == ("complete", 5, 5, 3, 0)
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_data WHERE batch_id=?", (first["batch_id"],)).fetchone()[0] == 5
    raw = memory_db.conn.execute("SELECT data,schema_version FROM collect_data WHERE business_key=?", ('["000","测试店铺","P000"]',)).fetchone()
    assert raw["schema_version"] == 1 and json.loads(raw["data"]) == rows[0][1]
    schema = memory_db.conn.execute("SELECT description,schema_json FROM collect_schemas WHERE platform=? AND data_type=?", (PLATFORM, DATA_TYPE)).fetchone()
    assert "官方导出XLSX" in schema["description"]
    assert len(json.loads(schema["schema_json"])["properties"]["fields"]["properties"]) == 488
    assert read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY) == [row[1] for row in rows]

    rows2 = [_record(f"{n:03d}", f"new{n}") for n in range(5)]
    second = store.save_snapshot(rows2, business_date="2026-12-26", chunk_size=2)
    assert second["batch_id"] != first["batch_id"] and second["count"] == 5
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_data").fetchone()[0] == 10
    assert read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY) == [row[1] for row in rows2]
    # 公共 read_latest 的 batch_id 只锁定时间窗：同日后续完整快照更新后，读最新有效结果。
    assert read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY, batch_id=first["batch_id"]) == [row[1] for row in rows2]

    empty = store.save_snapshot([], business_date="2026-12-26")
    assert empty["count"] == 0 and empty["total_parts"] == 1
    assert read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY) == []
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_data WHERE batch_id=?", (empty["batch_id"],)).fetchone()[0] == 0


def test_failed_part_transaction_rolls_back_and_retry_reuses_batch(memory_db):
    store = CollectionStore(memory_db)
    batch_id = "a" * 32
    bad = [_record("001", "ok"), _record("002", "ok"), _record("001", "duplicate")]
    with pytest.raises(sqlite3.IntegrityError):
        store.save_snapshot(bad, business_date="2026-12-26", batch_id=batch_id, chunk_size=10)
    batch = memory_db.conn.execute("SELECT * FROM collect_batches WHERE batch_id=?", (batch_id,)).fetchone()
    assert (batch["status"], batch["actual_count"], batch["success_parts"], batch["failed_parts"]) == ("running", 0, 0, 1)
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_data").fetchone()[0] == 0
    part = memory_db.conn.execute("SELECT status,retry_count,record_count FROM collect_parts WHERE batch_id=?", (batch_id,)).fetchone()
    assert tuple(part) == ("failed", 1, 0)

    fixed = [_record("001", "ok"), _record("002", "ok"), _record("003", "ok")]
    done = store.save_snapshot(fixed, business_date="2026-12-26", batch_id=batch_id, chunk_size=10)
    assert done == {"batch_id": batch_id, "count": 3, "total_parts": 1, "reused_complete": False}
    batch = memory_db.conn.execute("SELECT * FROM collect_batches WHERE batch_id=?", (batch_id,)).fetchone()
    assert (batch["status"], batch["actual_count"], batch["success_parts"], batch["failed_parts"]) == ("complete", 3, 1, 0)
    again = store.save_snapshot(fixed, business_date="2026-12-26", batch_id=batch_id, chunk_size=10)
    assert again["reused_complete"] is True and again["count"] == 3
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_data").fetchone()[0] == 3


def test_cross_part_duplicate_never_completes_and_empty_is_scoped(memory_db):
    store = CollectionStore(memory_db)
    batch_id = "b" * 32
    with pytest.raises(sqlite3.IntegrityError):
        store.save_snapshot(
            [_record("001"), _record("002"), _record("001")],
            business_date="2026-12-26",
            batch_id=batch_id,
            chunk_size=1,
        )
    batch = memory_db.conn.execute("SELECT status,actual_count,success_parts,failed_parts,total_parts FROM collect_batches WHERE batch_id=?", (batch_id,)).fetchone()
    assert tuple(batch) == ("running", 2, 2, 1, 3)
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_data").fetchone()[0] == 2

    # 另一个筛选范围使用相同业务键仍是独立快照；范围 A 的失败不影响范围 B。
    scope_b = "other-scope"
    result = store.save_snapshot([_record("001", "b")], business_date="2026-12-26", scope_key=scope_b)
    assert result["count"] == 1
    assert read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=scope_b) == [{"product_id": "001", "value": "b"}]
    assert read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY) == []
    assert report_scope(SHOP_LIST) != report_scope(SHOP_LIST[:-1])


def test_retry_rejects_same_part_count_with_different_boundaries(memory_db):
    """4 行按 2 行/片与 3 行/片都只有两个片号，重试必须比对真实行范围。"""

    store = CollectionStore(memory_db)
    batch_id = "d" * 32
    with pytest.raises(sqlite3.IntegrityError):
        store.save_snapshot(
            [_record("001"), _record("002"), _record("001"), _record("003")],
            business_date="2026-12-26",
            batch_id=batch_id,
            chunk_size=2,
        )
    assert store.get_batch(batch_id)["actual_count"] == 2
    fixed = [_record("001"), _record("002"), _record("003"), _record("004")]
    with pytest.raises(ValueError, match="范围不一致"):
        store.save_snapshot(
            [_record("001"), _record("002"), _record("003"), _record("004")],
            business_date="2026-12-26",
            batch_id=batch_id,
            chunk_size=3,
        )
    assert store.get_batch(batch_id)["actual_count"] == 2
    completed = store.save_snapshot(fixed, business_date="2026-12-26", batch_id=batch_id, chunk_size=2)
    assert completed["count"] == 4 and completed["total_parts"] == 2
    assert store.get_batch(batch_id)["status"] == "complete"
    saved = read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY)
    assert [item["product_id"] for item in saved] == ["001", "002", "003", "004"]


def test_schema_contract_is_not_overwritten_and_database_name_required(memory_db, monkeypatch):
    store = CollectionStore(memory_db)
    store.register_schema()
    memory_db.conn.execute("UPDATE collect_schemas SET schema_json=?", ('{"type":"array"}',))
    memory_db.conn.commit()
    with pytest.raises(RuntimeError, match="请新增版本"):
        store.register_schema()
    monkeypatch.delenv("MYSQL_COLLECTION_DATABASE", raising=False)
    with pytest.raises(RuntimeError, match="MYSQL_COLLECTION_DATABASE"):
        CollectionStore()


def test_default_business_date_uses_shanghai_yesterday_and_explicit_date():
    utc = timezone.utc
    # 北京时间已是 2026-12-27 00:30，UTC 仍是 26 日；默认必须取 26 日而不是 UTC 的 25 日。
    now = datetime(2026, 12, 26, 16, 30, tzinfo=utc)
    assert _business_date({}, now=now) == "2026-12-26"
    assert _business_date({"business_date": "2026-12-20"}, now=now) == "2026-12-20"


def test_registered_job_runs_export_parse_store_and_reuses_complete_batch(memory_db, monkeypatch):
    """走完整编排：合成官方 XLSX 经真实解析和真实公共仓储 SQL 落 SQLite。"""

    monkeypatch.setenv("BIANJIE_GOODS_CHUNK_SIZE", "2")
    monkeypatch.setattr(overview_app, "load_envs", lambda package: {})
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("bianjie.collect.repository.CollectionStore", lambda: real_store)
    calls = []

    class Client:
        def load_session(self, path=None):
            calls.append(("session", path))

    monkeypatch.setattr("bianjie.client.BianjieClient", Client)
    monkeypatch.setattr("bianjie.collect.export.fetch_goods_overview_total", lambda client, day: 2)
    monkeypatch.setattr("bianjie.collect.export.list_export_tasks", lambda client, day: [])
    monkeypatch.setattr(
        "bianjie.collect.export.create_goods_overview_export",
        lambda client, day, total, previous_ids: calls.append(("create", day, total)),
    )
    monkeypatch.setattr(
        "bianjie.collect.export.wait_for_export_ready",
        lambda client, day, **kwargs: {"id": "task-new", "fileName": "商品总览_店铺(多)_2026-12-26.xlsx"},
    )
    blob = _xlsx(2)
    monkeypatch.setattr("bianjie.collect.export.download_export_xlsx", lambda client, task: blob)

    result = overview_app.run({"business_date": "2026-12-26", "batch_id": "c" * 32, "task_id": "root-1"})
    assert result["ok"] is True and result["count"] == 2 and result["expected_count"] == 2
    assert result["batch_id"] == "c" * 32 and result["total_parts"] == 1 and result["export_task_id"] == "task-new"
    assert result["reused_complete"] is False
    assert calls == [("session", None), ("create", "2026-12-26", 2)]
    saved = read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY)
    assert [item["product_id"] for item in saved] == ["P0000", "P0001"]
    assert len(saved[0]["fields"]) == 488
    batch = real_store.get_batch("c" * 32)
    assert batch["status"] == "complete" and batch["actual_count"] == 2 and batch["expected_count"] == 2

    again = overview_app.run({"business_date": "2026-12-26", "batch_id": "c" * 32})
    assert again["reused_complete"] is True and again["export_task_id"] is None
    assert calls == [("session", None), ("create", "2026-12-26", 2)]
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_data").fetchone()[0] == 2


def test_registered_job_zero_total_writes_explicit_empty_snapshot(memory_db, monkeypatch):
    monkeypatch.setattr(overview_app, "load_envs", lambda package: {})
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("bianjie.collect.repository.CollectionStore", lambda: real_store)
    monkeypatch.setattr("bianjie.client.BianjieClient", lambda: type("Client", (), {"load_session": lambda self, path=None: None})())
    monkeypatch.setattr("bianjie.collect.export.fetch_goods_overview_total", lambda client, day: 0)

    def must_not_export(*args, **kwargs):
        raise AssertionError("total=0 时不应触发官方导出")

    for name in ("list_export_tasks", "create_goods_overview_export", "wait_for_export_ready", "download_export_xlsx"):
        monkeypatch.setattr(f"bianjie.collect.export.{name}", must_not_export)
    result = overview_app.run({"business_date": "2026-12-27"})
    assert result["ok"] is True and result["count"] == 0 and result["expected_count"] == 0
    assert result["total_parts"] == 1 and result["export_task_id"] is None
    assert real_store.get_batch(result["batch_id"])["status"] == "complete"
    assert read_latest(memory_db.cur, platform=PLATFORM, data_type=DATA_TYPE, scope_key=SCOPE_KEY) == []
