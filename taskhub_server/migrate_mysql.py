# -*- coding: utf-8 -*-
"""离线把恩零的 SQLite 库迁入专用 MySQL 8.4 数据库。

先停掉源端和目标端的恩零网关与后台进程。SQLite 写锁在 MySQL 提交前
一直持有，SQLite backup API 将 WAL 中已提交的数据一起复制到自动清理的临时库。
旧表升级只在临时库执行。目标端保持外键检查开启，所有业务行在同一个事务内导入。
"""

# argparse：校验源库参数，提供 python -m taskhub_server.migrate_mysql --help。
import argparse
# contextlib：closing 在异常时也会关闭数据库连接、释放锁并删除 SQLite 临时库。
from contextlib import closing
# pathlib：将 Windows 和 POSIX 的路径转成 SQLite URI，正确转义文件名。
from pathlib import Path
# sqlite3：打开并锁定源数据库，通过 backup 拷贝一致性快照。
import sqlite3
# sys：诊断写到 stderr，成功行数写到 stdout。
import sys
# typing：连接类型只在类型检查时加载，命令帮助不连接数据库。
from typing import TYPE_CHECKING

from .app import managed_update
from .app.db import init_schema
from .app.mysql_schema import (
    MYSQL_COLLATION,
    MYSQL_SERVER_LOCK_SQL,
    MYSQL_TABLE_DEFINITIONS,
    init_mysql_schema,
)

if TYPE_CHECKING:
    from .app.mysql_db import MySQLConnection


_BATCH_SIZE = 200
_LOCK_TABLE = "taskhub_write_lock"


class MigrationError(ValueError):
    """可直接显示的迁移诊断，不携带数据库字段值或凭据。"""


def _identifier(name: str) -> str:
    # 反引号在两个后端均可用于标识符，兼容 hub_settings 的保留字 key。
    return "`" + name.replace("`", "``") + "`"


def _prepare_snapshot(snapshot: sqlite3.Connection) -> None:
    tables = {
        row[0] for row in snapshot.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
        )
    }
    if not {"dispatch_tasks", "product_tasks"}.issubset(tables):
        raise MigrationError("源文件缺少恩零队列表")
    if tables.difference(MYSQL_TABLE_DEFINITIONS):
        raise MigrationError("SQLite 源库存在未定义迁移规则的表")
    if snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise MigrationError("SQLite 源快照未通过完整性检查")

    # 复用服务启动时的升级操作，使迁移值与旧 SQLite 库首次运行一致。
    init_schema(snapshot)
    if snapshot.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise MigrationError("SQLite 源快照存在违反外键约束的记录")

    try:
        updating = managed_update.paused(snapshot)
    except (TypeError, ValueError, AttributeError) as exc:
        raise MigrationError("SQLite 源库的维护状态无法解析") from exc
    if updating:
        raise MigrationError("SQLite 源库有未结束的维护批次，请完成或终止批次后迁移")
    snapshot.row_factory = sqlite3.Row
    # 旧版本可能仍在写入历史表，离线迁移须先确认旧服务已排空。
    if managed_update.running(snapshot) or snapshot.execute(
        "SELECT 1 FROM product_tasks WHERE status='执行中' LIMIT 1"
    ).fetchone():
        raise MigrationError("SQLite 源库仍有执行中任务，请先排空两个队列")


def _target_tables(conn: "MySQLConnection") -> set[str]:
    # CREATE TABLE IF NOT EXISTS 会沿用之前的表。确认目标使用 InnoDB，
    # 防止不支持事务的表参与导入，也避免把迁移跑到其他业务的数据库。
    tables = set()
    rows = conn.execute(
        "SELECT TABLE_NAME, ENGINE, TABLE_COLLATION FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = DATABASE()"
    ).fetchall()
    for table, engine, collation in rows:
        if table not in MYSQL_TABLE_DEFINITIONS and table != _LOCK_TABLE:
            raise MigrationError("MySQL 目标库存在非恩零表，请使用专用数据库")
        if engine != "InnoDB" or collation != MYSQL_COLLATION:
            raise MigrationError(f"MySQL 表 {table} 的存储引擎或排序规则不符合恩零表结构")
        tables.add(table)
    return tables


def _assert_empty(conn: "MySQLConnection", tables: set[str]) -> None:
    for table in sorted(tables):
        # 初始化后允许写锁行，业务表必须为空，避免合并或覆盖历史记录。
        guard = " WHERE id <> 1" if table == _LOCK_TABLE else ""
        if conn.execute(f"SELECT 1 FROM {_identifier(table)}{guard} LIMIT 1").fetchone():
            raise MigrationError(f"MySQL 目标表 {table} 已有数据，请使用空库")


def _restore_sequences(snapshot: sqlite3.Connection, conn: "MySQLConnection") -> None:
    # SQLite AUTOINCREMENT 记住曾使用过的最大 ID，日志客户端也用 ID 作增量游标。
    # 即使源库已清理尾部日志，也让第一条新日志的 ID 超过所有旧 ID。
    # ALTER 会隐式提交，须在持有会话锁且目标为空时执行，再开始数据事务。
    for table, seq in snapshot.execute("SELECT name, seq FROM sqlite_sequence"):
        if "AUTO_INCREMENT" not in MYSQL_TABLE_DEFINITIONS.get(table, ""):
            raise MigrationError("SQLite 自增记录与恩零表结构不一致")
        if not isinstance(seq, int) or not 0 <= seq < 2**63 - 1:
            raise MigrationError(f"表 {table} 的 SQLite 自增序列超出可迁移范围")
        conn.execute(f"ALTER TABLE {_identifier(table)} AUTO_INCREMENT = {seq + 1}")


def _copy_table(snapshot: sqlite3.Connection, conn: "MySQLConnection", table: str) -> int:
    table_sql = _identifier(table)
    source_columns = snapshot.execute(f"PRAGMA table_info({table_sql})").fetchall()
    column_names = [row["name"] for row in source_columns]
    target_columns = {row[0] for row in conn.execute(f"SHOW COLUMNS FROM {table_sql}")}
    if set(column_names) != target_columns:
        raise MigrationError(f"表 {table} 的 SQLite 与 MySQL 字段不一致")

    # PRAGMA 的 pk 是列在主键中的序号（非主键为 0），可保留用户角色关系的复合键顺序。
    primary_key = sorted((row["pk"], row["name"]) for row in source_columns if row["pk"])
    key_indexes = [column_names.index(name) for _, name in primary_key]
    keys_sql = ", ".join(_identifier(name) for _, name in primary_key)
    columns_sql = ", ".join(_identifier(name) for name in column_names)
    values_sql = ", ".join("?" for _ in column_names)
    key_values_sql = ", ".join("?" for _ in primary_key)
    select_sql = f"SELECT {columns_sql} FROM {table_sql}"
    insert_sql = f"INSERT INTO {table_sql} ({columns_sql}) VALUES ({values_sql})"
    readback_sql = f"{select_sql} WHERE ({keys_sql}) >= ({key_values_sql}) ORDER BY {keys_sql} LIMIT ?"
    source_rows = snapshot.execute(f"{select_sql} ORDER BY {keys_sql}")

    total = 0
    while batch := source_rows.fetchmany(_BATCH_SIZE):
        records = [tuple(row) for row in batch]
        conn.executemany(insert_sql, records)
        # 按本批起始主键定位，不需要深度 OFFSET，也无需把日志表整张读回内存。
        first_key = tuple(records[0][index] for index in key_indexes)
        copied = conn.execute(readback_sql, (*first_key, len(records))).fetchall()
        if [tuple(row[name] for name in column_names) for row in copied] != records:
            raise MigrationError(f"表 {table} 的数据回读校验失败")
        total += len(records)
    if conn.execute(f"SELECT COUNT(*) FROM {table_sql}").fetchone()[0] != total:
        raise MigrationError(f"表 {table} 的导入行数与源库不一致")
    return total


def _import_snapshot(snapshot: sqlite3.Connection, conn: "MySQLConnection") -> dict[str, int]:
    result = conn.execute(MYSQL_SERVER_LOCK_SQL).fetchone()
    if result is None or result[0] != 1:
        raise MigrationError("MySQL 目标库正在被恩零使用，请先停止网关或其他迁移进程")
    _assert_empty(conn, _target_tables(conn))
    # DDL 会隐式提交，放在数据导入事务外。失败重试时可复用已建好的空表。
    init_mysql_schema(conn)
    _restore_sequences(snapshot, conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        # 持有写锁后再检查，防止两个迁移进程同时校验空库后分别导入。
        _assert_empty(conn, set(MYSQL_TABLE_DEFINITIONS) | {_LOCK_TABLE})
        counts = {}
        for table in MYSQL_TABLE_DEFINITIONS:
            try:
                counts[table] = _copy_table(snapshot, conn, table)
            except MigrationError:
                raise
            except Exception as exc:
                # 数据库驱动的报错可能包含 SQL 值，仅报告表名与错误类别。
                raise MigrationError(f"表 {table} 导入失败（{type(exc).__name__}）") from exc
        conn.commit()
        return counts
    except BaseException:
        conn.rollback()
        raise


def migrate(source_path: Path) -> dict[str, int]:
    """从指定的源文件导入，返回各业务表行数。"""
    from .app.mysql_db import connect_mysql

    source_uri = source_path.resolve().as_uri()
    # mode=rw 只打开已有文件。BEGIN IMMEDIATE 需要可写句柄，但整个源事务
    # 仅持锁，文件中的业务行不会被更新。timeout=0 使现有写者触发立即退出。
    try:
        source = sqlite3.connect(f"{source_uri}?mode=rw", uri=True, timeout=0)
    except sqlite3.Error as exc:
        raise MigrationError("无法打开现有 SQLite 源库，请检查路径和访问权限") from exc
    with closing(source):
        try:
            source.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise MigrationError("无法锁定 SQLite 源库，请先停止写入进程") from exc
        # 写事务本身不能作为 backup 的读取句柄。用第二条只读连接读取已提交
        # 快照；SQLite 的空路径表示私有临时数据库，随连接关闭自动清理。
        with closing(sqlite3.connect("")) as snapshot:
            with closing(sqlite3.connect(f"{source_uri}?mode=ro", uri=True, timeout=0)) as reader:
                reader.backup(snapshot)
            _prepare_snapshot(snapshot)
            try:
                target = connect_mysql()
            except ValueError as exc:
                raise MigrationError("请检查目标库的 TASKHUB_MYSQL_* 环境变量") from exc
            with closing(target):
                return _import_snapshot(snapshot, target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在恩零网关停机后将 SQLite 迁入空 MySQL 库")
    parser.add_argument("--source", type=Path, required=True, help="已有的恩零 SQLite 文件")
    args = parser.parse_args(argv)
    try:
        counts = migrate(args.source)
    except MigrationError as exc:
        print(f"迁移失败：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        # 退出码 1 供运维脚本识别失败，错误详情不打印连接参数或业务字段。
        print(f"迁移失败（{type(exc).__name__}），请检查数据库连接、版本和访问权限", file=sys.stderr)
        return 1
    for table, count in counts.items():
        print(f"{table} {count}")
    return 0


if __name__ == "__main__":
    # SystemExit 将 main 的返回值传给调用方作为进程退出码。
    raise SystemExit(main())
