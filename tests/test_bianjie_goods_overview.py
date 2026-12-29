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
from datetime import datetime, timedelta, timezone
# pathlib：读取生产统一采集库建表脚本。
from pathlib import Path

# openpyxl：构造与官方导出相同的 488 列双层表头测试夹具。
from openpyxl import Workbook
# pytest：参数化、异常断言与依赖注入。
import pytest

import applications.bianjie_goods_overview.main as overview_app
from applications.bianjie_goods_overview.main import _business_date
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
from applications.bianjie_goods_overview.src.parser import (
    EXPECTED_FIELD_KEYS,
    EXPECTED_HEADERS,
    parse_goods_overview,
)
from applications.bianjie_goods_overview.src.repository import CollectionStore
from taskhub_collection.repository import read_latest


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
    conn.create_function("GET_LOCK", 2, lambda name, timeout: 1)
    conn.create_function("RELEASE_LOCK", 1, lambda name: 1)
    conn.executescript(
        "CREATE TABLE collect_schemas("
        "id INTEGER PRIMARY KEY, platform TEXT NOT NULL, data_type TEXT NOT NULL, "
        "schema_version INTEGER NOT NULL, description TEXT NOT NULL, schema_json TEXT NOT NULL, "
        "UNIQUE(platform,data_type,schema_version));"
    )
    sql_path = Path(__file__).resolve().parents[1] / "sdks/collection/src/taskhub_collection/sql/schema.sql"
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
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("applications.bianjie_goods_overview.src.repository.CollectionStore", lambda: real_store)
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
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("applications.bianjie_goods_overview.src.repository.CollectionStore", lambda: real_store)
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


def test_completed_batch_rejects_changed_rows(memory_db):
    """已完成快照只有业务键和内容均一致时才允许复用。"""
    store = CollectionStore(memory_db)
    options = dict(business_date="2026-12-26", batch_id="c" * 32)
    original = [_record("001", "old"), _record("002", "old")]
    store.save_snapshot(original, **options)
    for changed in (_record("001", "new"), _record("003", "old")):
        with pytest.raises(ValueError, match="不一致"):
            store.save_snapshot([changed, original[1]], **options)
    assert store.save_snapshot(original, **options)["reused_complete"]


def _taskhub_bi_payload(**overrides):
    """构造 恩零 领取信封中与边界账号登录有关的字段，不连接真实网关。"""

    payload = {
        "business_date": "2026-12-27",
        "_worker_device_id": "waai052",
        "shop_info": {
            "shop_key": "BI-test",
            "platform": "BI",
            "accounts": [
                {
                    "account_name": "bi-login-account",
                    "login_id": "intranet-account-alias",
                    "phone": "13000000000",
                    "password": "p@ss word",
                    "enabled": True,
                    "login_device_ids": ["waai052"],
                }
            ],
        },
    }
    payload.update(overrides)
    return payload


def test_taskhub_credentials_select_enabled_device_account_without_trimming_password(monkeypatch):
    payload = _taskhub_bi_payload()
    payload["shop_info"]["accounts"].insert(
        0,
        {
            "account_name": "disabled-account",
            "password": "disabled-secret",
            "enabled": False,
            "login_device_ids": ["waai052"],
        },
    )
    monkeypatch.setenv("BIANJIE_USERNAME", "env-user-must-not-win")
    monkeypatch.setenv("BIANJIE_PASSWORD", "env-password-must-not-win")
    assert overview_app._taskhub_login_credentials(payload) == ("bi-login-account", "p@ss word")

    # 没有 恩零 信封时，本机 CLI 才回退 .env 的凭据。
    monkeypatch.setenv("BIANJIE_USERNAME", "env-user")
    monkeypatch.setenv("BIANJIE_PASSWORD", "env-password")
    assert overview_app._taskhub_login_credentials({}) == ("env-user", "env-password")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"platform": "pdd"}, "不是边界BI"),
        ({"login_device_ids": ["another-worker"]}, "没有可在当前设备使用"),
        ({"enabled": False}, "没有可在当前设备使用"),
        ({"password": ""}, "缺少登录账号或密码"),
        ({"account_name": "", "login_id": "", "phone": ""}, "缺少登录账号或密码"),
    ],
)
def test_taskhub_credentials_reject_wrong_platform_device_or_incomplete_account(monkeypatch, changes, message):
    payload = _taskhub_bi_payload()
    platform = changes.pop("platform", None)
    if platform is not None:
        payload["shop_info"]["platform"] = platform
    payload["shop_info"]["accounts"][0].update(changes)
    monkeypatch.delenv("BIANJIE_USERNAME", raising=False)
    monkeypatch.delenv("BIANJIE_PASSWORD", raising=False)
    with pytest.raises(RuntimeError, match=message):
        overview_app._taskhub_login_credentials(payload)


def test_taskhub_credentials_require_explicit_account_when_multiple_are_eligible():
    payload = _taskhub_bi_payload()
    payload["shop_info"]["accounts"].append(
        {
            "account_name": "bi-second-account",
            "password": "second-secret",
            "enabled": True,
            "login_device_ids": ["waai052"],
        }
    )
    with pytest.raises(RuntimeError, match="多个可用边界BI账号"):
        overview_app._taskhub_login_credentials(payload)
    payload["account_name"] = "bi-second-account"
    assert overview_app._taskhub_login_credentials(payload) == ("bi-second-account", "second-secret")


def test_missing_session_without_payload_or_env_credentials_keeps_original_error(monkeypatch):
    monkeypatch.delenv("BIANJIE_USERNAME", raising=False)
    monkeypatch.delenv("BIANJIE_PASSWORD", raising=False)

    class Client:
        def load_session(self, path=None):
            raise FileNotFoundError("session missing")

    with pytest.raises(FileNotFoundError, match="session missing"):
        overview_app._load_or_login(Client(), {}, None, overview_app.get_logger("test"))


def test_registered_job_auto_logs_in_with_taskhub_account_when_session_missing(memory_db, monkeypatch, tmp_path):
    """D 盘副本无 Session 时，应从领取信封直接登录，保存会话且回执不泄漏密码。"""

    session_file = str(tmp_path / "bianjie-session.json")
    monkeypatch.setenv("BIANJIE_SESSION_FILE", session_file)
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("applications.bianjie_goods_overview.src.repository.CollectionStore", lambda: real_store)
    calls = []

    class Client:
        def load_session(self, path=None):
            calls.append(("load", path))
            raise FileNotFoundError(path or "default session")

        def login(self, username, password, device_id):
            calls.append(("login", username, password, device_id))
            return {"code": 0}

        def save_session(self, path=None):
            calls.append(("save", path))

    monkeypatch.setattr("bianjie.client.BianjieClient", Client)
    monkeypatch.setattr(overview_app, "_bianjie_login_device_id", lambda: "browser-fingerprint-from-device-store")
    monkeypatch.setattr("bianjie.collect.export.fetch_goods_overview_total", lambda client, day: 0)

    result = overview_app.run(_taskhub_bi_payload())
    assert result["ok"] is True and result["count"] == 0 and result["business_date"] == "2026-12-27"
    assert calls == [
        ("load", session_file),
        ("login", "bi-login-account", "p@ss word", "browser-fingerprint-from-device-store"),
        ("save", session_file),
    ]
    assert real_store.get_batch(result["batch_id"])["platform"] == PLATFORM
    serialized = json.dumps(result, ensure_ascii=False)
    assert "p@ss word" not in serialized and "bi-login-account" not in serialized


def test_registered_job_reuses_existing_session_even_when_taskhub_credentials_present(memory_db, monkeypatch, tmp_path):
    session_file = str(tmp_path / "existing-session.json")
    monkeypatch.setenv("BIANJIE_SESSION_FILE", session_file)
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("applications.bianjie_goods_overview.src.repository.CollectionStore", lambda: real_store)
    calls = []

    class Client:
        def load_session(self, path=None):
            calls.append(("load", path))

        def login(self, *args, **kwargs):
            raise AssertionError("已有 Session 时不应重复登录")

        def save_session(self, path=None):
            raise AssertionError("已有 Session 时不应覆盖会话文件")

    monkeypatch.setattr("bianjie.client.BianjieClient", Client)
    monkeypatch.setattr(overview_app, "_bianjie_login_device_id", lambda: pytest.fail("不应解析登录设备"))
    monkeypatch.setattr("bianjie.collect.export.fetch_goods_overview_total", lambda client, day: 0)

    result = overview_app.run(_taskhub_bi_payload())
    assert result["ok"] is True and calls == [("load", session_file)]


def test_registered_job_relogs_in_once_when_api_reports_session_expired(memory_db, monkeypatch, tmp_path):
    session_file = str(tmp_path / "expired-session.json")
    monkeypatch.setenv("BIANJIE_SESSION_FILE", session_file)
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("applications.bianjie_goods_overview.src.repository.CollectionStore", lambda: real_store)
    calls = []

    class Client:
        def load_session(self, path=None):
            calls.append(("load", path))

        def login(self, username, password, device_id):
            calls.append(("login", username, device_id))

        def save_session(self, path=None):
            calls.append(("save", path))

    total_calls = 0

    def fetch_total(client, day):
        nonlocal total_calls
        total_calls += 1
        if total_calls == 1:
            raise BianjieExportError("查询商品总览 失败: code=-1 登录已过期")
        return 0

    monkeypatch.setattr("bianjie.client.BianjieClient", Client)
    monkeypatch.setattr(overview_app, "_bianjie_login_device_id", lambda: "browser-fingerprint")
    monkeypatch.setattr("bianjie.collect.export.fetch_goods_overview_total", fetch_total)

    result = overview_app.run(_taskhub_bi_payload())
    assert result["ok"] is True and total_calls == 2
    assert calls == [("load", session_file), ("login", "bi-login-account", "browser-fingerprint"), ("save", session_file)]


@pytest.mark.parametrize("code", [100013, 500])
def test_registered_job_does_not_blindly_relogin_on_risk_or_other_error(memory_db, monkeypatch, tmp_path, code):
    monkeypatch.setenv("BIANJIE_SESSION_FILE", str(tmp_path / "session.json"))
    real_store = CollectionStore(memory_db)
    monkeypatch.setattr("applications.bianjie_goods_overview.src.repository.CollectionStore", lambda: real_store)

    class Client:
        def load_session(self, path=None):
            return None

        def login(self, *args, **kwargs):
            raise AssertionError("风控或其他错误不能触发自动重登")

    def reject(client, day):
        raise BianjieExportError(f"查询商品总览 失败: code={code} 平台拒绝")

    monkeypatch.setattr("bianjie.client.BianjieClient", Client)
    monkeypatch.setattr("bianjie.collect.export.fetch_goods_overview_total", reject)
    with pytest.raises(BianjieExportError, match=f"code={code}"):
        overview_app.run(_taskhub_bi_payload())
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_batches").fetchone()[0] == 0


# 隔离的利润同步测试使用虚拟表，禁止访问企业真实数据。
import copy  # 模拟远端响应的独立副本。
import hashlib  # 构造唯一测试批次。
from applications.bianjie_goods_overview.src.bi_profit_sync import BiProfitSync
APP_TOKEN, CONFIG_TABLE_ID, TARGET_TABLE_ID = "test_app", "test_config", "test_target"

def _seed_pdd_stable(memory_db, *, day: str, shop_id: str, rows: list[tuple[str, str]], suffix: str) -> str:
    """通过公共表约束造一份已完成的拼多多稳定成本快照，供利润同步单测读取。"""

    conn = memory_db.conn
    batch_id = hashlib.md5(f"{day}:{shop_id}:{suffix}".encode()).hexdigest()
    conn.execute(
        "INSERT INTO collect_batches(batch_id,job_name,platform,data_type,scope_key,start_date,end_date,"
        "collect_mode,expected_count,actual_count,total_parts,success_parts,status,finished_at) "
        "VALUES(?,?,?,?,?,?,?,'snapshot',?,?,1,1,'complete','2026-12-27 18:10:00.000')",
        (batch_id, "pdd_stable_cost_detail", "pdd", "stable_cost_detail", shop_id, day, day, len(rows), len(rows)),
    )
    cur = conn.execute(
        "INSERT INTO collect_parts(batch_id,part_key,part_type,record_count,status,finished_at) "
        "VALUES(?,?,'object',?,'complete','2026-12-27 18:10:00.000')",
        (batch_id, "all", len(rows)),
    )
    for index, (goods_id, spend) in enumerate(rows):
        raw = json.dumps({"goods_id": goods_id, "spend": spend, "shop_id": shop_id}, ensure_ascii=False)
        key = json.dumps([goods_id, str(index)], ensure_ascii=False)
        conn.execute(
            "INSERT INTO collect_data(platform,data_type,scope_key,business_date,business_key,business_key_hash,"
            "batch_id,part_id,data,data_hash,schema_version) VALUES('pdd','stable_cost_detail',?,?,?,?,?,?,?,?,1)",
            (shop_id, day, key, hashlib.sha256(f"{batch_id}:{index}".encode()).digest(), batch_id, cur.lastrowid,
             raw, hashlib.sha256(raw.encode()).digest()),
        )
    conn.commit()
    return batch_id


def _bi_row(channel: str, shop: str, product_id: str, profit: str, spend: str, name: str | None = None) -> tuple[list[str], dict]:
    """构造解析后的边界明细，金额故意是字符串以检验 Decimal 解析。"""

    return ([channel, shop, product_id], {
        "product_id": product_id,
        "product_name": name or f"商品{product_id}",
        "channel": channel,
        "shop": shop,
        "fields": {"T_利润(支付预估)": profit, "R_推广花费(支付预估)": spend},
    })


class _FakeFeishu:
    """飞书多维表格内存替身：公式字段由服务端计算，不能在 fields 中写回。"""

    def __init__(self, *, config: list[dict], target: list[dict] | None = None):
        self.tables = {CONFIG_TABLE_ID: copy.deepcopy(config), TARGET_TABLE_ID: copy.deepcopy(target or [])}
        self.counter = 0
        self.calls: list[str] = []
        self.fail_create_after_write = False
        self.fail_update_before_write = False

    def _rows(self, table_id):
        return self.tables[table_id]

    @staticmethod
    def _materialize_formula(fields: dict) -> dict:
        """真实飞书会自动生成唯一键公式；替身按同一公式补上只读展示值。"""

        result = copy.deepcopy(fields)
        if "唯一键" not in result and result.get("数据日期"):
            day = datetime.fromtimestamp(result["数据日期"] / 1000, timezone(timedelta(hours=8))).date().isoformat()
            result["唯一键"] = f'{day}_{result.get("店铺名称", "")}_{result.get("商品ID", "")}'
        return result

    def list_records(self, app_token, table_id, **kwargs):
        assert app_token == APP_TOKEN and kwargs.get("max_pages") is None
        self.calls.append(f"list:{table_id}")
        return copy.deepcopy(self._rows(table_id))

    def batch_update_records(self, app_token, table_id, records):
        assert app_token == APP_TOKEN and table_id == TARGET_TABLE_ID
        if self.fail_update_before_write:
            raise TimeoutError("模拟更新请求在发送前超时")
        self.calls.append("update")
        by_id = {row["record_id"]: row for row in self._rows(table_id)}
        for item in records:
            by_id[item["record_id"]]["fields"].update(copy.deepcopy(item["fields"]))
        return {"records": []}

    def batch_create_records(self, app_token, table_id, records):
        assert app_token == APP_TOKEN and table_id == TARGET_TABLE_ID
        self.calls.append("create")
        result = []
        for item in records:
            self.counter += 1
            rid = f"rec_new_{self.counter}"
            self._rows(table_id).append({"record_id": rid, "fields": self._materialize_formula(item["fields"])})
            result.append({"record_id": rid, "fields": copy.deepcopy(item["fields"])})
        if self.fail_create_after_write:
            raise TimeoutError("模拟飞书已写入但响应丢失")
        return {"records": result}

    def batch_delete_records(self, app_token, table_id, record_ids):
        assert app_token == APP_TOKEN and table_id == TARGET_TABLE_ID
        self.calls.append("delete")
        ids = set(record_ids)
        self.tables[table_id] = [row for row in self._rows(table_id) if row["record_id"] not in ids]
        return {"records": []}


def _config_row(shop_id: str, name: str, *, enabled=True, scope="稳定成本推广") -> dict:
    return {"record_id": f"cfg_{shop_id}", "fields": {"店铺ID": shop_id, "店铺名称": name, "是否启用": enabled, "采集范围": [scope]}}


def _target_seed(day: str, shop: str, goods_id: str, rid: str, shop_id: str = "old:保留日期") -> dict:
    fields = {
        "唯一键": f"{day}_{shop}_{goods_id}",
        "数据日期": int(datetime.fromisoformat(day).replace(tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000),
        "店铺ID": shop_id,
        "店铺名称": shop,
        "商品ID": goods_id,
        "商品名称": "旧日期数据",
    }
    return {"record_id": rid, "fields": fields}


def _sync(memory_db, client: _FakeFeishu) -> BiProfitSync:
    return BiProfitSync(db=memory_db, client=client, app_token=APP_TOKEN, config_table_id=CONFIG_TABLE_ID, target_table_id=TARGET_TABLE_ID, allow_delete=True)


def test_bi_profit_sync_replaces_day_preserves_history_and_reuses_idempotently(memory_db):
    """真实仓储SQL造数：按商品汇总PDD成本，保留其他日期、清占位、同日幂等重跑。"""

    store = CollectionStore(memory_db)
    day = "2026-12-27"
    _seed_pdd_stable(memory_db, day=day, shop_id="S1", rows=[("P1", "10.10"), ("P1", "4.90"), ("P9", "99.00")], suffix="a")
    first = store.save_snapshot([
        _bi_row("PDD", "拼多多旗舰店", "P1", "1,100.50", "20.25"),
        _bi_row("DY", "抖音旗舰店", "D1", "-3.25", "0"),
        _bi_row("JD", "京东店", "P1", "50", "10"),
    ], business_date=day, task_id="task-boundary-1")
    history = [
        _target_seed("2026-12-26", "拼多多旗舰店", "P1", "rec_history"),
        {"record_id": "rec_placeholder", "fields": {"唯一键": "__"}},
    ]
    client = _FakeFeishu(config=[_config_row("S1", "拼多多旗舰店")], target=history)
    engine = _sync(memory_db, client)

    # 未授权清理时必须在首次写入前停止，不能先改表再报错。
    engine.allow_delete = False
    blocked = engine.run({"business_date": day, "task_id": "task-blocked"})
    assert blocked["error_code"] == "delete_disabled"
    assert all(call.startswith("list:") for call in client.calls)
    engine.allow_delete = True
    result = engine.run({"business_date": day, "task_id": "task-sync-1"})
    assert result["ok"] is True, result
    assert (result["rows"], result["created"], result["updated"], result["unchanged"], result["deleted"]) == (3, 3, 0, 0, 1)
    assert result["source_batch_id"] == first["batch_id"] and result["empty"] is False
    rows = client.tables[TARGET_TABLE_ID]
    by_key = {row["fields"]["唯一键"]: row for row in rows}
    assert set(by_key) == {"2026-12-26_拼多多旗舰店_P1", "2026-12-27_拼多多旗舰店_P1", "2026-12-27_抖音旗舰店_D1", "2026-12-27_京东店_P1"}
    assert "rec_history" in {row["record_id"] for row in rows}
    p1 = by_key[f"{day}_拼多多旗舰店_P1"]["fields"]
    d1 = by_key[f"{day}_抖音旗舰店_D1"]["fields"]
    jd = by_key[f"{day}_京东店_P1"]["fields"]
    assert p1["店铺ID"] == "S1" and p1["BI利润"] == 1100.5 and p1["BI推广花费"] == 20.25
    # 商品 P1 的两条推广明细合并为 15；同店的 P9 花费不得摊进来，非PDD商品仍为 0。
    assert p1["稳定成本推广花费"] == 15.0
    assert jd["稳定成本推广花费"] == 0.0 and jd["店铺ID"] == "JD:京东店"
    assert d1["店铺ID"] == "DY:抖音旗舰店" and d1["BI利润"] == -3.25
    assert p1["数据来源"] == "边界BI" and p1["任务ID"] == "task-boundary-1"
    assert p1["采集时间"] == int(datetime(2026, 12, 27, 18, tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)
    assert p1["数据日期"] == int(datetime(2026, 12, 27, tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)

    before = copy.deepcopy(client.tables[TARGET_TABLE_ID])
    second = engine.run({"business_date": day, "task_id": "task-sync-2"})
    assert second["ok"] is True, second
    assert (second["created"], second["updated"], second["unchanged"], second["deleted"]) == (0, 0, 3, 0)
    assert client.tables[TARGET_TABLE_ID] == before and len(client.tables[TARGET_TABLE_ID]) == 4
    ledger = memory_db.conn.execute("SELECT status,retry_count FROM collect_sync_records WHERE target_type='bianjie_goods_overview_bi_profit'").fetchall()
    assert len(ledger) == 3 and {row["status"] for row in ledger} == {"synced"}

    # 同一业务日的新完整批次替换旧行；另一个日期不参与清理。
    store.save_snapshot([_bi_row("PDD", "拼多多旗舰店", "P1", "1,200.00", "30")], business_date=day, task_id="task-boundary-2")
    third = engine.run({"business_date": day, "task_id": "task-sync-3"})
    assert third["ok"] is True, third
    assert (third["created"], third["updated"], third["unchanged"], third["deleted"]) == (0, 1, 0, 2)
    by_key = {row["fields"]["唯一键"]: row for row in client.tables[TARGET_TABLE_ID]}
    assert set(by_key) == {"2026-12-26_拼多多旗舰店_P1", f"{day}_拼多多旗舰店_P1"}
    assert by_key[f"{day}_拼多多旗舰店_P1"]["fields"]["BI利润"] == 1200.0

    # 空完整快照必须清掉该日全部受管旧行，历史日期继续保留。
    empty = store.save_snapshot([], business_date=day)
    fourth = engine.run({"business_date": day})
    assert fourth["ok"] is True and fourth["empty"] is True and fourth["rows"] == 0
    assert fourth["source_batch_id"] == empty["batch_id"] and fourth["deleted"] == 1
    rows = client.tables[TARGET_TABLE_ID]
    assert [row["record_id"] for row in rows] == ["rec_history"]
    statuses = memory_db.conn.execute("SELECT status,COUNT(*) AS n FROM collect_sync_records GROUP BY status").fetchall()
    assert {row["status"]: row["n"] for row in statuses} == {"deleted": 3}


def test_bi_profit_sync_requires_all_enabled_pdd_snapshots_before_any_write(memory_db):
    store = CollectionStore(memory_db)
    day = "2026-12-27"
    _seed_pdd_stable(memory_db, day=day, shop_id="S1", rows=[("P1", "10")], suffix="a")
    store.save_snapshot([_bi_row("PDD", "店A", "P1", "100", "1"), _bi_row("PDD", "店B", "P2", "200", "2")], business_date=day)
    client = _FakeFeishu(config=[_config_row("S1", "店A"), _config_row("S2", "店B")])

    failed = _sync(memory_db, client).run({"business_date": day})
    assert failed["ok"] is False and failed["error_code"] == "missing_pdd_snapshot"
    assert client.tables[TARGET_TABLE_ID] == [] and set(client.calls) == {"list:" + CONFIG_TABLE_ID}
    assert memory_db.conn.execute("SELECT COUNT(*) FROM collect_sync_records").fetchone()[0] == 0

    _seed_pdd_stable(memory_db, day=day, shop_id="S2", rows=[("P2", "25.5")], suffix="b")
    ok = _sync(memory_db, client).run({"business_date": day})
    assert ok["ok"] is True and ok["created"] == 2


def test_bi_profit_sync_recovers_after_response_loss_without_duplicate_rows(memory_db):
    """飞书实际已新增但响应丢失：先记 unknown，重试列表回查后更新，不重复创建。"""

    store = CollectionStore(memory_db)
    day = "2026-12-27"
    store.save_snapshot([_bi_row("DY", "抖音店", "D1", "10", "2")], business_date=day)
    client = _FakeFeishu(config=[])
    client.fail_create_after_write = True
    engine = _sync(memory_db, client)
    failed = engine.run({"business_date": day})
    assert failed["ok"] is False and failed["error_code"] == "feishu_write_unknown"
    assert len(client.tables[TARGET_TABLE_ID]) == 1
    state = memory_db.conn.execute("SELECT status,error_message FROM collect_sync_records").fetchone()
    assert state["status"] == "unknown" and state["error_message"] == "TimeoutError"

    client.fail_create_after_write = False
    ok = engine.run({"business_date": day})
    assert ok["ok"] is True, ok
    assert (ok["created"], ok["updated"], ok["unchanged"], ok["deleted"]) == (0, 1, 0, 0)
    assert len(client.tables[TARGET_TABLE_ID]) == 1
    state = memory_db.conn.execute("SELECT status,synced_at FROM collect_sync_records").fetchone()
    assert state["status"] == "synced" and state["synced_at"] is not None

    # 更新请求明确未发送时同样先记 unknown；服务端仍是旧值，重试会更新到目标值。
    store.save_snapshot([_bi_row("DY", "抖音店", "D1", "11", "2")], business_date=day)
    client.fail_update_before_write = True
    failed_update = engine.run({"business_date": day})
    assert failed_update["ok"] is False and failed_update["error_code"] == "feishu_write_unknown"
    assert client.tables[TARGET_TABLE_ID][0]["fields"]["BI利润"] == 10
    client.fail_update_before_write = False
    recovered = engine.run({"business_date": day})
    assert recovered["ok"] is True and recovered["updated"] == 1
    assert client.tables[TARGET_TABLE_ID][0]["fields"]["BI利润"] == 11


def test_bi_profit_sync_rejects_unmanaged_same_day_and_logical_key_collision_before_write(memory_db):
    store = CollectionStore(memory_db)
    day = "2026-12-27"
    store.save_snapshot([_bi_row("DY", "抖音店", "D1", "10", "0")], business_date=day)
    rogue = _target_seed(day, "其他店", "X1", "rec_rogue", shop_id="DY:其他店")
    client = _FakeFeishu(config=[], target=[rogue])
    blocked = _sync(memory_db, client).run({"business_date": day})
    assert blocked["ok"] is False and blocked["error_code"] == "unmanaged_target_row"
    assert client.tables[TARGET_TABLE_ID] == [rogue] and "create" not in client.calls and "update" not in client.calls

    # 同名同商品来自两个渠道时目标公式唯一键相同，必须先阻断，不能相互覆盖。
    memory_db.conn.execute("DELETE FROM collect_batches")
    memory_db.conn.execute("DELETE FROM collect_parts")
    memory_db.conn.execute("DELETE FROM collect_data")
    memory_db.conn.commit()
    store.save_snapshot([
        _bi_row("PDD", "同名店", "G1", "10", "1"),
        _bi_row("DY", "同名店", "G1", "20", "0"),
    ], business_date=day)
    _seed_pdd_stable(memory_db, day=day, shop_id="S9", rows=[("G1", "1")], suffix="dup")
    clean = _FakeFeishu(config=[_config_row("S9", "同名店")])
    blocked = _sync(memory_db, clean).run({"business_date": day})
    assert blocked["ok"] is False and blocked["error_code"] == "duplicate_logical_key"
    assert clean.tables[TARGET_TABLE_ID] == [] and "create" not in clean.calls
