"""给 TaskHub 提供 MySQL 8.4 连接和现有业务 SQL 所需的兼容层。

PyMySQL 负责参数转义、结果读取和网络通信。本模块保留业务代码依赖的按列取值、
延迟开启写事务和单条领取事务约定。建表和迁移直接使用 MySQL SQL，其他方言差异
只针对已经使用的固定语句，避免通用替换改变字段或字符串的含义。
"""

from __future__ import annotations

# os：从环境变量读取网关专属的 MySQL 连接配置。
import os

# re：识别固定 SQL 写法，以及需要转换的引号外问号占位符。
import re

# sqlite3：兼容现有业务层的数据库约束异常捕获。
import sqlite3

# collections.abc：标注参数序列、结果迭代器及开发环境的配置映射。
from collections.abc import Iterable, Iterator, Mapping, Sequence

# PyMySQL：用 Connection 和缓冲游标执行 MySQL 语句，避免手工拼接参数。
import pymysql
from pymysql.constants import CLIENT, ER

from .mysql_schema import MYSQL_COLLATION


_WRITE_VERBS = {"INSERT", "UPDATE", "DELETE", "REPLACE"}
_DDL_VERBS = {"ALTER", "CREATE", "DROP", "RENAME", "TRUNCATE"}
_SQL_TOKEN = re.compile(
    r"""'(?:''|\\.|[^'\\])*'|"(?:""|\\.|[^"\\])*"|`(?:``|[^`])*`"""
    r"|--(?=\s)[^\r\n]*|#[^\r\n]*|/\*.*?\*/|\?",
    re.DOTALL,
)
_IDEMPOTENT_INSERT = re.compile(
    r"INSERT OR IGNORE INTO (admin_user_roles|dispatch_log_entries)\b"
)
_IDEMPOTENT_COLUMNS = {"admin_user_roles": "role_id", "dispatch_log_entries": "seq"}
_SCALAR_JSON = re.compile(
    r"\bjson_extract\(((?:(?:task|dispatch_tasks)\.)?payload_json), ('\$\.[a-z_.]+')\)",
    re.IGNORECASE,
)
_TYPE_JSON = re.compile(
    r"\bjson_type\(((?:task\.)?payload_json), ('\$\.[a-z_.]+')\)",
    re.IGNORECASE,
)
_DURATION_MAX = re.compile(
    r"\bMAX\(0, ((?:run\.)?finished_at - (?:run\.)?started_at)\)", re.IGNORECASE
)


def _rewrite_sql(sql: str) -> str:
    """仅转换 TaskHub 的几个固定 SQLite 写法，其他原生 SQL 原样交给驱动。"""
    if sql == "SELECT value_json FROM hub_settings WHERE key = ?":
        return "SELECT value_json FROM hub_settings WHERE `key` = ?"

    # 两张表都靠主键作 upsert。MySQL 的 key 是保留字，行别名指向待写入的值。
    if sql.startswith("INSERT INTO hub_settings(") and "ON CONFLICT(key)" in sql:
        return (
            "INSERT INTO hub_settings(`key`, value_json, updated_at) VALUES (?, ?, ?) "
            "AS incoming ON DUPLICATE KEY UPDATE "
            "value_json = incoming.value_json, updated_at = incoming.updated_at"
        )
    if sql.startswith("INSERT INTO managed_update(") and "ON CONFLICT(id)" in sql:
        return (
            "INSERT INTO managed_update(id, state_json) VALUES (1, ?) "
            "AS incoming ON DUPLICATE KEY UPDATE state_json = incoming.state_json"
        )

    insert = _IDEMPOTENT_INSERT.match(sql)
    if insert:
        # 角色绑定和日志补传只忽略重复的联合主键。自赋值仍保留严格模式和外键校验。
        table = insert[1]
        column = _IDEMPOTENT_COLUMNS[table]
        return (
            f"INSERT INTO {table}{sql[insert.end():]} "
            f"ON DUPLICATE KEY UPDATE {column} = {table}.{column}"
        )

    # SQLite 返回 SQL 字符串或 NULL。MySQL 的 JSON null 与 SQL NULL 不同，
    # 需要先辨认 JSON 类型，再取字符串；字符串 "null" 仍保留原值。
    # 结果与标识符列使用相同排序规则，保留大小写及尾部空格的精确比较。
    sql = _SCALAR_JSON.sub(
        rf"(CASE WHEN JSON_TYPE(JSON_EXTRACT(\1, \2)) COLLATE {MYSQL_COLLATION} = 'NULL' "
        r"THEN NULL "
        rf"ELSE JSON_UNQUOTE(JSON_EXTRACT(\1, \2)) END COLLATE {MYSQL_COLLATION})",
        sql,
    )
    sql = _TYPE_JSON.sub(
        rf"LOWER(JSON_TYPE(JSON_EXTRACT(\1, \2)) COLLATE {MYSQL_COLLATION})", sql
    )
    # SQLite 的双参数 MAX 是逐行取值。MySQL 用 GREATEST 实现同样语义。
    return _DURATION_MAX.sub(r"GREATEST(0, \1)", sql)


def _bind_qmark(sql: str) -> str:
    # PyMySQL 使用 %s，百分号本身要转义。字符串、标识符和注释里的问号保持原样。
    return _SQL_TOKEN.sub(
        lambda token: "%s" if token[0] == "?" else token[0], sql.replace("%", "%%")
    )


class _Row:
    """支持数字下标、字段名和 dict(row)，复用游标提供的列名顺序。"""

    def __init__(self, columns: tuple[str, ...], values: tuple[object, ...]) -> None:
        self._columns = columns
        self._values = values

    def keys(self) -> tuple[str, ...]:
        return self._columns

    def __getitem__(self, key: str | int | slice):
        if isinstance(key, str):
            try:
                key = self._columns.index(key)
            except ValueError:
                raise IndexError(f"查询结果没有列 {key!r}") from None
        return self._values[key]

    def __iter__(self) -> Iterator[object]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)


class _Result:
    """消费缓冲结果时保留 fetchone、fetchall 与迭代的共享位置。"""

    def __init__(
        self,
        columns: tuple[str, ...] = (),
        rows: Iterable[tuple[object, ...]] = (),
        *,
        rowcount: int = -1,
        lastrowid: int | None = None,
    ) -> None:
        self._rows = (_Row(columns, row) for row in rows)
        self.rowcount = rowcount
        self.lastrowid = lastrowid

    def fetchone(self) -> _Row | None:
        return next(self._rows, None)

    def fetchall(self) -> list[_Row]:
        return list(self._rows)

    def __iter__(self) -> Iterator[_Row]:
        return self._rows


class MySQLConnection:
    """由 TaskHub 串行使用的连接；掉线时由外层在新的业务操作中重建。"""

    dialect = "mysql"

    def __init__(self, raw: pymysql.Connection) -> None:
        self._raw = raw
        self._in_transaction = False
        self._transaction_failed = False

    @property
    def open(self) -> bool:
        return self._raw.open

    @property
    def in_transaction(self) -> bool:
        return self.open and self._in_transaction

    def _check_ready(self) -> None:
        if not self.open:
            raise sqlite3.ProgrammingError("MySQL 连接已关闭")
        if self._transaction_failed:
            raise sqlite3.OperationalError("MySQL 写事务已中断，需要先回滚")

    def _begin(self) -> None:
        if self.in_transaction:
            # MySQL 再次 BEGIN 会隐式提交之前的事务。调用方意外嵌套时直接报错。
            raise sqlite3.OperationalError("MySQL 写事务已经开启")
        self._raw.begin()
        self._in_transaction = True

    def _prepare(self, sql: str) -> str:
        self._check_ready()
        if not sql:
            raise sqlite3.ProgrammingError("SQL 不能为空")
        verb = sql.split(maxsplit=1)[0].upper()
        if verb in _WRITE_VERBS and not self.in_transaction:
            self._begin()
        if verb in _DDL_VERBS and self.in_transaction:
            raise sqlite3.OperationalError("MySQL 建表与修改表结构需要在写事务外执行")
        return _rewrite_sql(sql)

    def _execute(self, sql: str, parameters, *, many: bool = False) -> _Result:
        try:
            with self._raw.cursor() as cursor:
                if many:
                    cursor.executemany(_bind_qmark(sql), parameters)
                else:
                    cursor.execute(
                        sql if parameters is None else _bind_qmark(sql), parameters
                    )
                # 驱动已在内存缓冲整份结果。关闭游标后仍可迭代这些行。
                columns = tuple(column[0] for column in cursor.description or ())
                rows = cursor.fetchall() if columns else ()
                return _Result(
                    columns, rows, rowcount=cursor.rowcount, lastrowid=cursor.lastrowid
                )
        except pymysql.IntegrityError as exc:
            raise sqlite3.IntegrityError(str(exc)) from exc
        except pymysql.OperationalError as exc:
            if self.in_transaction and exc.args[0] in (ER.LOCK_DEADLOCK, ER.LOCK_WAIT_TIMEOUT):
                # MySQL 可能已自动回滚整个事务，禁止后续写入落入自动提交模式。
                self._transaction_failed = True
            raise

    def execute(self, sql: str, parameters: Sequence[object] | None = None) -> _Result:
        sql = sql.strip().removesuffix(";").rstrip()
        if sql.upper() == "BEGIN IMMEDIATE":
            self._check_ready()
            self._begin()
            try:
                # InnoDB 只锁这一行，其他连接的领取事务需等到此处提交或回滚。
                lock = self._execute(
                    "SELECT id FROM taskhub_write_lock WHERE id = 1 FOR UPDATE", None
                )
                if lock.fetchone() is None:
                    raise RuntimeError("TaskHub MySQL 数据库缺少领取锁记录")
            except BaseException:
                self.rollback()
                raise
            return _Result()
        return self._execute(self._prepare(sql), parameters)

    def executemany(self, sql: str, parameters: Iterable[Sequence[object]]) -> _Result:
        batch = list(parameters)
        if not batch:
            return _Result(rowcount=0)
        return self._execute(self._prepare(sql.strip().removesuffix(";")), batch, many=True)

    def commit(self) -> None:
        self._check_ready()
        if self.in_transaction:
            self._raw.commit()
            self._in_transaction = False

    def rollback(self) -> None:
        if self.in_transaction:
            try:
                self._raw.rollback()
            except BaseException:
                # 回滚状态无法确认时关闭连接，让服务器释放事务和会话锁。
                self.close()
                raise
        self._in_transaction = False
        self._transaction_failed = False

    def close(self) -> None:
        if self.open:
            self._raw.close()

    def __enter__(self) -> MySQLConnection:
        self._check_ready()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        # 与 SQLite 的 with conn 一样，退出时只结束事务，连接留给后续请求。
        if exc_type is not None:
            self.rollback()
        else:
            try:
                self.commit()
            except BaseException:
                self.rollback()
                raise


def connect_mysql(
    *, fallback_config: Mapping[str, str | None] | None = None
) -> MySQLConnection:
    """连接 TaskHub 调度库。传入开发配置时才允许复用业务 MYSQL_* 配置。"""
    def config(suffix: str, default: str = "") -> str:
        scoped_name = f"TASKHUB_MYSQL_{suffix}"
        scoped = os.getenv(scoped_name)
        if scoped is not None:
            return scoped
        # dotenv_values 返回配置映射，开发回退不会把业务凭据写进进程环境。
        if fallback_config is not None:
            scoped = fallback_config.get(scoped_name)
            if scoped is not None:
                return scoped
            name = f"MYSQL_{suffix}"
            fallback = os.getenv(name, fallback_config.get(name))
            if fallback is not None:
                return fallback
        return default

    required = ("USER", "PASSWORD", "DATABASE")
    options = {name: config(name) for name in required}
    missing = [f"TASKHUB_MYSQL_{name}" for name in required if not options[name]]
    if missing:
        raise ValueError("缺少 MySQL 调度库配置 " + "、".join(missing))
    host = config("HOST", "127.0.0.1").strip()
    try:
        port = int(config("PORT", "3306"))
        timeout = int(config("CONNECT_TIMEOUT", "10"))
    except ValueError:
        raise ValueError("TASKHUB_MYSQL_PORT 和连接超时必须是整数") from None
    if not host or not 1 <= port <= 65535 or timeout <= 0:
        raise ValueError("TASKHUB_MYSQL_HOST、TASKHUB_MYSQL_PORT 或连接超时配置无效")

    raw = pymysql.connect(
        host=host,
        port=port,
        user=options["USER"],
        password=options["PASSWORD"],
        database=options["DATABASE"],
        connect_timeout=timeout,
        # 已建立的 TCP 会话也可能中断。为读写加上限，避免占住共享连接。
        read_timeout=30,
        write_timeout=30,
        charset="utf8mb4",
        collation=MYSQL_COLLATION,
        # 匹配行未变化时，SQLite 的 UPDATE rowcount 仍计入这一行。
        client_flag=CLIENT.FOUND_ROWS,
        # 无事务 SELECT 不持有跨请求快照，写入由适配器先开启事务再执行。
        autocommit=True,
    )
    try:
        with raw.cursor() as cursor:
            # 沿用数据库设置并要求严格校验；迁移时零 ID 原样入库。
            cursor.execute(
                "SET SESSION sql_mode = CONCAT_WS(',', NULLIF(@@SESSION.sql_mode, ''), "
                "'STRICT_ALL_TABLES', 'NO_AUTO_VALUE_ON_ZERO', 'NO_ENGINE_SUBSTITUTION'), "
                "SESSION foreign_key_checks = 1"
            )
            cursor.execute("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
    except BaseException:
        raw.close()
        raise
    return MySQLConnection(raw)
