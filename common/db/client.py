# -*- coding: utf-8 -*-
"""MySQL 通用客户端（对照影刀 module1，失败抛异常）。

能力
----
query / batch_insert / batch_update / batch_upsert / batch_delete /
delete_by_sql / describe / field_names。

设计取舍
--------
- 影刀把错误当字符串返回；本仓统一抛 ``DbError``，调用方可捕获。
- 默认 ``DictCursor``（上架规格表按字段名取）；``as_list=True`` 对齐影刀纯列表。
- WHERE 条件仍允许调用方拼字符串（与影刀一致），**调用方自行防注入**。

标准库 / 第三方
--------------
"""

from __future__ import annotations

# contextlib：连接上下文，保证关闭。
from contextlib import contextmanager

# typing：结果类型。
from typing import Any, Generator, Iterable, Sequence

from .config import DbConfigError, load_mysql_config

try:
    # pymysql：纯 Python MySQL 驱动；DictCursor 行→dict。
    import pymysql
    from pymysql.cursors import Cursor, DictCursor
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "缺少 pymysql。请执行: pip install pymysql"
    ) from exc


class DbError(Exception):
    """数据库操作失败。"""


def quote_ident(name: str) -> str:
    """表名/字段名用反引号包裹，内部反引号加倍。"""
    raw = str(name or "").strip()
    if not raw:
        raise DbError("标识符不能为空")
    return "`" + raw.replace("`", "``") + "`"


class MysqlClient:
    """短连接 MySQL 客户端：每次操作 connect → 执行 → close。"""

    def __init__(
        self,
        *,
        host: str | None = None,
        user: str | None = None,
        password: str | None = None,
        database: str | None = None,
        charset: str | None = None,
        connect_timeout: int | float | None = None,
    ) -> None:
        try:
            self._cfg = load_mysql_config(
                host=host,
                user=user,
                password=password,
                database=database,
                charset=charset,
                connect_timeout=connect_timeout,
            )
        except DbConfigError as exc:
            raise DbError(str(exc)) from exc

    @property
    def config_public(self) -> dict[str, Any]:
        """脱敏后的连接摘要（不含密码明文）。"""
        return {
            "host": self._cfg["host"],
            "user": self._cfg["user"],
            "password": "***",
            "database": self._cfg["database"],
            "charset": self._cfg["charset"],
            "connect_timeout": self._cfg["connect_timeout"],
        }

    @contextmanager
    def connection(
        self, *, dict_rows: bool = True
    ) -> Generator[tuple[Any, Any], None, None]:
        """yield ``(conn, cursor)``；异常时 rollback。"""
        cursor_cls: type[Cursor] = DictCursor if dict_rows else Cursor
        conn = None
        cursor = None
        try:
            conn = pymysql.connect(**self._cfg, cursorclass=cursor_cls)
            cursor = conn.cursor()
            yield conn, cursor
        except pymysql.MySQLError as exc:
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
            raise DbError(self._friendly_mysql_error(exc)) from exc
        finally:
            if cursor is not None:
                try:
                    cursor.close()
                except Exception:  # noqa: BLE001
                    pass
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    def _friendly_mysql_error(exc: BaseException) -> str:
        text = str(exc)
        if "Unknown database" in text:
            return f"数据库不存在或名称错误: {text}"
        if "Access denied" in text:
            return "数据库访问被拒绝，请检查 MYSQL_USER / MYSQL_PASSWORD"
        if "Can't connect" in text:
            return "无法连接 MySQL，请检查 MYSQL_HOST 与网络"
        return f"数据库错误: {text}"

    def query(
        self,
        *,
        table: str,
        fields: str = "*",
        where: str | None = None,
        limit: int | None = None,
        as_list: bool = False,
        params: Sequence[Any] | None = None,
    ) -> list[Any]:
        """SELECT。默认返回 dict 列表；``as_list=True`` 时单字段一维、多字段二维。

        ``where`` 为裸 SQL 片段（不含 WHERE 关键字），可用 ``%s`` 占位并由
        ``params`` 绑定；拼字面量时调用方需自行转义。
        """
        safe_table = quote_ident(table)
        field_sql = fields.strip() if fields and fields.strip() != "*" else "*"
        if field_sql != "*":
            parts = [p.strip() for p in field_sql.split(",") if p.strip()]
            field_sql = ", ".join(quote_ident(p) if p != "*" else "*" for p in parts)
        sql = f"SELECT {field_sql} FROM {safe_table}"
        if where:
            sql += f" WHERE {where}"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        with self.connection(dict_rows=not as_list) as (_conn, cursor):
            cursor.execute(sql, tuple(params or ()))
            rows = cursor.fetchall()

        if not as_list:
            return list(rows)

        if fields.strip() == "*":
            return [list(row) for row in rows]
        field_count = len([f.strip() for f in fields.split(",") if f.strip()])
        if field_count == 1:
            return [row[0] for row in rows]
        return [list(row) for row in rows]

    def batch_insert(
        self,
        *,
        table: str,
        fields: str,
        data_list: Sequence[Sequence[Any]],
    ) -> int:
        """批量 INSERT；返回影响行数。``fields='*'`` 时 DESCRIBE 后插全列。"""
        if not data_list:
            return 0
        safe_table = quote_ident(table)
        with self.connection(dict_rows=False) as (conn, cursor):
            field_list = self._resolve_field_list(cursor, safe_table, fields)
            fields_sql = ", ".join(quote_ident(f) for f in field_list)
            placeholders = ", ".join(["%s"] * len(field_list))
            sql = (
                f"INSERT INTO {safe_table} ({fields_sql}) VALUES ({placeholders})"
            )
            affected = cursor.executemany(sql, list(data_list))
            conn.commit()
            return int(affected or 0)

    def batch_update(
        self,
        *,
        table: str,
        update_fields: str,
        where_fields: str | None = None,
        data_list: Sequence[Sequence[Any]],
        index_fields: str | None = None,
    ) -> int:
        """批量更新。

        - 指定 ``index_fields``：走 ``INSERT ... ON DUPLICATE KEY UPDATE``
          （data 行 = 更新值… + 索引值…）
        - 否则：``UPDATE ... WHERE``（data 行 = 更新值… + where 值…）
        """
        if not data_list:
            return 0
        safe_table = quote_ident(table)
        update_list = [f.strip() for f in update_fields.split(",") if f.strip()]
        if not update_list:
            raise DbError("update_fields 不能为空")

        with self.connection(dict_rows=False) as (conn, cursor):
            if index_fields and index_fields.strip():
                index_list = [f.strip() for f in index_fields.split(",") if f.strip()]
                all_fields = update_list + index_list
                fields_sql = ", ".join(quote_ident(f) for f in all_fields)
                placeholders = ", ".join(["%s"] * len(all_fields))
                update_clause = ", ".join(
                    f"{quote_ident(f)} = VALUES({quote_ident(f)})" for f in update_list
                )
                sql = (
                    f"INSERT INTO {safe_table} ({fields_sql}) VALUES ({placeholders}) "
                    f"ON DUPLICATE KEY UPDATE {update_clause}"
                )
            else:
                if not where_fields or not where_fields.strip():
                    raise DbError("未指定 index_fields 时必须提供 where_fields")
                where_list = [f.strip() for f in where_fields.split(",") if f.strip()]
                set_clause = ", ".join(f"{quote_ident(f)} = %s" for f in update_list)
                where_clause = " AND ".join(
                    f"{quote_ident(f)} = %s" for f in where_list
                )
                sql = (
                    f"UPDATE {safe_table} SET {set_clause} WHERE {where_clause}"
                )
            affected = cursor.executemany(sql, list(data_list))
            conn.commit()
            return int(affected or 0)

    def batch_upsert(
        self,
        *,
        table: str,
        fields: str,
        data_list: Sequence[Sequence[Any]],
        index_fields: str | None = None,
    ) -> int:
        """INSERT ... ON DUPLICATE KEY UPDATE；未传 index 则用表主键。"""
        if not data_list:
            return 0
        safe_table = quote_ident(table)
        with self.connection(dict_rows=False) as (conn, cursor):
            field_list = self._resolve_field_list(cursor, safe_table, fields)
            if index_fields and index_fields.strip():
                index_list = [f.strip() for f in index_fields.split(",") if f.strip()]
            else:
                cursor.execute(f"DESCRIBE {safe_table}")
                index_list = [row[0] for row in cursor.fetchall() if row[3] == "PRI"]
                if not index_list:
                    raise DbError(
                        f"表 {table} 无主键，请手动指定 index_fields"
                    )
            update_list = [f for f in field_list if f not in index_list]
            if not update_list:
                raise DbError("没有可更新的非索引字段")
            fields_sql = ", ".join(quote_ident(f) for f in field_list)
            placeholders = ", ".join(["%s"] * len(field_list))
            update_clause = ", ".join(
                f"{quote_ident(f)} = VALUES({quote_ident(f)})" for f in update_list
            )
            sql = (
                f"INSERT INTO {safe_table} ({fields_sql}) VALUES ({placeholders}) "
                f"ON DUPLICATE KEY UPDATE {update_clause}"
            )
            affected = cursor.executemany(sql, list(data_list))
            conn.commit()
            return int(affected or 0)

    def batch_delete(
        self,
        *,
        table: str,
        where_fields: str,
        data_list: Sequence[Any],
    ) -> int:
        """批量删除。单字段用 IN；多字段用 OR 连接 AND。"""
        if not data_list:
            return 0
        safe_table = quote_ident(table)
        where_list = [f.strip() for f in where_fields.split(",") if f.strip()]
        if not where_list:
            raise DbError("where_fields 不能为空")

        first = data_list[0]
        is_multi = isinstance(first, (list, tuple)) and len(first) > 0

        with self.connection(dict_rows=False) as (conn, cursor):
            if is_multi:
                if len(where_list) != len(first):
                    raise DbError(
                        "多字段删除时 where_fields 数量与每行数据数量不匹配"
                    )
                conditions: list[str] = []
                flat: list[Any] = []
                for row in data_list:
                    if len(row) != len(where_list):
                        raise DbError("data_list 某行长度与 where_fields 不匹配")
                    parts = [f"{quote_ident(f)} = %s" for f in where_list]
                    conditions.append("(" + " AND ".join(parts) + ")")
                    flat.extend(row)
                sql = (
                    f"DELETE FROM {safe_table} WHERE " + " OR ".join(conditions)
                )
                affected = cursor.execute(sql, flat)
            else:
                if len(where_list) != 1:
                    raise DbError("单字段删除时 where_fields 只能有一个字段")
                placeholders = ", ".join(["%s"] * len(data_list))
                sql = (
                    f"DELETE FROM {safe_table} WHERE "
                    f"{quote_ident(where_list[0])} IN ({placeholders})"
                )
                affected = cursor.execute(sql, list(data_list))
            conn.commit()
            return int(affected or 0)

    def delete_by_sql(self, sql: str) -> int:
        """执行完整 DELETE 语句（必须以 DELETE 开头）。"""
        text = (sql or "").strip()
        if not text:
            raise DbError("sql 不能为空")
        if not text.upper().startswith("DELETE"):
            raise DbError("sql 必须以 DELETE 开头")
        with self.connection(dict_rows=False) as (conn, cursor):
            affected = cursor.execute(text)
            conn.commit()
            return int(affected or 0)

    def describe(self, table: str) -> dict[str, Any]:
        """表结构摘要：fields / primary_keys / unique_keys / can_use_upsert。"""
        safe_table = quote_ident(table)
        with self.connection(dict_rows=False) as (_conn, cursor):
            cursor.execute(f"DESCRIBE {safe_table}")
            table_info = cursor.fetchall()
            cursor.execute(f"SHOW INDEX FROM {safe_table}")
            index_info = cursor.fetchall()

        fields: list[str] = []
        primary_keys: list[str] = []
        unique_keys: list[str] = []
        for row in table_info:
            name = row[0]
            key_type = row[3]
            fields.append(name)
            if key_type == "PRI":
                primary_keys.append(name)
            elif key_type == "UNI":
                unique_keys.append(name)

        unique_indexes: list[str] = []
        for row in index_info:
            # SHOW INDEX: Non_unique=0 表示唯一
            if row[1] != 0:
                continue
            index_name = row[2]
            if index_name not in unique_indexes:
                unique_indexes.append(index_name)

        return {
            "table_name": table,
            "fields": fields,
            "primary_keys": primary_keys,
            "unique_keys": unique_keys,
            "unique_indexes": unique_indexes,
            "has_primary_key": bool(primary_keys),
            "has_unique_index": bool(unique_keys) or bool(unique_indexes),
            "can_use_upsert": bool(primary_keys)
            or bool(unique_keys)
            or bool(unique_indexes),
        }

    def field_names(self, table: str) -> list[str]:
        """返回表字段名一维列表。"""
        return list(self.describe(table)["fields"])

    @staticmethod
    def _resolve_field_list(cursor: Any, safe_table: str, fields: str) -> list[str]:
        raw = (fields or "").strip()
        if not raw:
            raise DbError("fields 不能为空")
        if raw == "*":
            cursor.execute(f"DESCRIBE {safe_table}")
            return [row[0] for row in cursor.fetchall()]
        return [f.strip() for f in raw.split(",") if f.strip()]
