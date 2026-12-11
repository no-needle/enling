"""验证 TaskHub MySQL 适配层的参数转换、领取锁和事务失败处理。"""

# sqlite3：现有业务代码通过这里的异常类型识别约束冲突。
import sqlite3

# unittest.mock：替身记录驱动调用，覆盖无需 MySQL 实例即可验证的协议边界。
from unittest.mock import MagicMock

# PyMySQL：使用驱动的真实错误类型和 MySQL 服务端错误码。
import pymysql
from pymysql.constants import ER

# pytest：共享连接替身并核对异常类型。
import pytest

from taskhub_server.app.mysql_db import MySQLConnection, connect_mysql
from taskhub_server.app import db, store


@pytest.fixture
def connection():
    raw = MagicMock(spec=pymysql.Connection)
    raw.open = True
    cursor = raw.cursor.return_value.__enter__.return_value
    cursor.description = (("label",), ("value",))
    cursor.fetchall.return_value = (("第一条", 10), ("第二条", 20))
    return MySQLConnection(raw), raw, cursor


def test_select_binds_values_and_reads_rows_without_a_transaction(connection):
    conn, raw, cursor = connection
    result = conn.execute("SELECT '?%' AS label, ? AS value /* ?% */", ("引号' % ?",))

    cursor.execute.assert_called_once_with(
        "SELECT '?%%' AS label, %s AS value /* ?%% */", ("引号' % ?",)
    )
    row = result.fetchone()
    assert row[0] == row["label"] == "第一条"
    assert dict(row) == {"label": "第一条", "value": 10}
    assert [row[1] for row in result] == [20]
    assert result.fetchall() == []
    assert not conn.in_transaction
    raw.begin.assert_not_called()


def test_begin_immediate_locks_singleton_and_never_commits_nested_transaction(connection):
    conn, raw, cursor = connection
    conn.execute("BEGIN IMMEDIATE")
    cursor.execute.assert_called_once_with(
        "SELECT id FROM taskhub_write_lock WHERE id = 1 FOR UPDATE", None
    )
    conn.execute("UPDATE dispatch_tasks SET status = ? WHERE task_id = ?", ("执行中", "a"))
    with pytest.raises(sqlite3.OperationalError, match="已经开启"):
        conn.execute("BEGIN IMMEDIATE")

    raw.begin.assert_called_once_with()
    raw.commit.assert_not_called()
    assert conn.in_transaction
    conn.commit()
    raw.commit.assert_called_once_with()
    assert not conn.in_transaction


def test_constraint_errors_rollback_and_duplicate_logs_keep_strict_mode(connection):
    conn, raw, cursor = connection
    cursor.executemany.side_effect = pymysql.IntegrityError(ER.NO_REFERENCED_ROW_2, "外键不存在")
    with pytest.raises(sqlite3.IntegrityError), conn:
        conn.executemany(
            "INSERT OR IGNORE INTO dispatch_log_entries(run_id, seq, created_at, content) "
            "VALUES (?, ?, ?, ?)",
            [("不存在", 1, 42, "日志")],
        )

    raw.begin.assert_called_once_with()
    raw.rollback.assert_called_once_with()
    raw.commit.assert_not_called()
    cursor.executemany.assert_called_once_with(
        "INSERT INTO dispatch_log_entries(run_id, seq, created_at, content) "
        "VALUES (%s, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE seq = dispatch_log_entries.seq",
        [("不存在", 1, 42, "日志")],
    )


def test_deadlock_prevents_more_writes_until_explicit_rollback(connection):
    conn, raw, cursor = connection
    statement = "UPDATE dispatch_tasks SET status = ? WHERE task_id = ?"
    arguments = ("执行中", "a")
    cursor.execute.side_effect = pymysql.OperationalError(ER.LOCK_DEADLOCK, "死锁")
    with pytest.raises(pymysql.OperationalError):
        conn.execute(statement, arguments)

    with pytest.raises(sqlite3.OperationalError, match="需要先回滚"):
        conn.execute(statement, arguments)
    cursor.execute.assert_called_once()
    raw.begin.assert_called_once_with()

    conn.rollback()
    cursor.execute.side_effect = None
    conn.execute(statement, arguments)
    assert raw.begin.call_count == 2


def test_requeue_self_join_translates_qualified_json_scalar_and_type(connection):
    conn, raw, cursor = connection
    cursor.description = None
    cursor.rowcount = 0
    assert store.requeue_dispatch_by_id(conn, "a") is None

    raw.begin.assert_called_once_with()
    _, update, _ = cursor.execute.call_args_list
    sql = update.args[0]
    assert "LEFT JOIN dispatch_tasks AS downstream" in sql
    assert "JSON_UNQUOTE(JSON_EXTRACT(task.payload_json, '$.downstream_task_id'))" in sql
    assert (
        "LOWER(JSON_TYPE(JSON_EXTRACT(task.payload_json, '$.downstream')) "
        "COLLATE utf8mb4_0900_bin) = 'object'"
    ) in sql


def test_explicit_test_database_does_not_read_development_configuration(monkeypatch, tmp_path):
    def unexpected_config():
        pytest.fail("测试 SQLite 不应读取开发库配置")

    monkeypatch.setattr(db, "server_config", unexpected_config)
    monkeypatch.setattr(db.Database, "_connect_mysql", staticmethod(unexpected_config))
    database = db.Database(tmp_path / "test.db")
    try:
        assert database.backend == "sqlite"
        database.check()
    finally:
        database.close()


def test_development_config_prefers_taskhub_values_and_uses_mysql_aliases(monkeypatch):
    monkeypatch.setenv("TASKHUB_MYSQL_USER", "taskhub_test")
    monkeypatch.setenv("MYSQL_PASSWORD", "test-only-password")
    monkeypatch.delenv("TASKHUB_MYSQL_PASSWORD", raising=False)
    monkeypatch.delenv("TASKHUB_MYSQL_DATABASE", raising=False)
    monkeypatch.delenv("MYSQL_DATABASE", raising=False)
    monkeypatch.delenv("TASKHUB_MYSQL_PORT", raising=False)
    monkeypatch.delenv("TASKHUB_MYSQL_HOST", raising=False)
    monkeypatch.delenv("TASKHUB_MYSQL_CONNECT_TIMEOUT", raising=False)
    monkeypatch.delenv("MYSQL_CONNECT_TIMEOUT", raising=False)
    connect = MagicMock()
    monkeypatch.setattr(pymysql, "connect", connect)

    connect_mysql(fallback_config={
        "TASKHUB_MYSQL_USER": "ignored_user",
        "TASKHUB_MYSQL_HOST": "taskhub_test.example",
        "TASKHUB_MYSQL_PORT": "3307",
        "MYSQL_USER": "ignored_legacy_user",
        "MYSQL_PASSWORD": "ignored_legacy_password",
        "MYSQL_DATABASE": "taskhub_test_db",
    })

    config = connect.call_args.kwargs
    assert config["host"] == "taskhub_test.example"
    assert config["port"] == 3307
    assert config["user"] == "taskhub_test"
    assert config["password"] == "test-only-password"
    assert config["database"] == "taskhub_test_db"


def test_production_requires_taskhub_mysql_settings_even_with_worker_config(monkeypatch):
    monkeypatch.delenv("TASKHUB_MYSQL_USER", raising=False)
    monkeypatch.delenv("TASKHUB_MYSQL_PASSWORD", raising=False)
    monkeypatch.delenv("TASKHUB_MYSQL_DATABASE", raising=False)
    monkeypatch.setenv("MYSQL_USER", "worker_test")
    monkeypatch.setenv("MYSQL_PASSWORD", "test-only-password")
    monkeypatch.setenv("MYSQL_DATABASE", "worker_test_db")
    connect = MagicMock()
    monkeypatch.setattr(pymysql, "connect", connect)

    with pytest.raises(ValueError, match="TASKHUB_MYSQL_USER"):
        connect_mysql()
    connect.assert_not_called()
