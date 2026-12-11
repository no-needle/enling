# -*- coding: utf-8 -*-
"""用户、角色与权限管理。SQLite 和 MySQL 各自初始化表结构，共用角色数据。"""

from __future__ import annotations

# json：权限列表。
import json

# os：默认管理员口令。
import os

# sqlite3：原有 SQLite 连接与行对象的类型标注。
import sqlite3

# typing：
from typing import Any

from .permissions import (
    ALL_PERMISSIONS,
    OPERATOR_PERMS,
    ROLE_ADMIN,
    ROLE_OPERATOR,
    ROLE_VIEWER,
    VIEWER_PERMS,
)
from .security import hash_password, verify_password
from .store import _now


def _row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {k: r[k] for k in r.keys()}


def ensure_iam_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS admin_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS admin_roles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role_key TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            permissions_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS admin_user_roles (
            user_id INTEGER NOT NULL,
            role_id INTEGER NOT NULL,
            PRIMARY KEY (user_id, role_id),
            FOREIGN KEY(user_id) REFERENCES admin_users(id) ON DELETE CASCADE,
            FOREIGN KEY(role_id) REFERENCES admin_roles(id) ON DELETE CASCADE
        );
        """
    )


def ensure_default_iam(conn: sqlite3.Connection) -> None:
    """预置角色与默认管理员（仅当用户表为空）。"""
    if getattr(conn, "dialect", "sqlite") == "sqlite":
        # MySQL 在打开 Database 时创建权限表，避免再执行 SQLite 的 DDL。
        ensure_iam_schema(conn)
    now = _now()

    def _ensure_role(key: str, name: str, desc: str, perms: tuple[str, ...]) -> None:
        # 仅首次插入；已存在则不覆盖 permissions_json，避免冲掉管理页配置
        row = conn.execute(
            "SELECT id FROM admin_roles WHERE role_key = ?", (key,)
        ).fetchone()
        if row is not None:
            return
        body = json.dumps(list(perms), ensure_ascii=False)
        conn.execute(
            """
            INSERT INTO admin_roles(
                role_key, display_name, description, permissions_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (key, name, desc, body, now, now),
        )

    _ensure_role(ROLE_ADMIN, "管理员", "全部权限", ALL_PERMISSIONS)
    _ensure_role(ROLE_OPERATOR, "运维", "任务与设备日常操作", OPERATOR_PERMS)
    _ensure_role(ROLE_VIEWER, "只读", "仅查看", VIEWER_PERMS)

    n = conn.execute("SELECT COUNT(*) AS n FROM admin_users").fetchone()["n"]
    if int(n) > 0:
        return

    user = (os.getenv("TASKHUB_ADMIN_USER") or "admin").strip() or "admin"
    pwd = (os.getenv("TASKHUB_ADMIN_PASSWORD") or "admin123").strip() or "admin123"
    cur = conn.execute(
        """
        INSERT INTO admin_users(
            username, password_hash, display_name, enabled, created_at, updated_at
        ) VALUES (?, ?, ?, 1, ?, ?)
        """,
        (user, hash_password(pwd), "默认管理员", now, now),
    )
    uid = int(cur.lastrowid)
    admin_role = conn.execute(
        "SELECT id FROM admin_roles WHERE role_key = ?", (ROLE_ADMIN,)
    ).fetchone()
    if admin_role is not None:
        conn.execute(
            "INSERT OR IGNORE INTO admin_user_roles(user_id, role_id) VALUES (?, ?)",
            (uid, int(admin_role["id"])),
        )


def list_permissions_catalog() -> list[dict[str, str]]:
    from .permissions import PERMISSION_CATALOG

    return [{"code": k, "label": v} for k, v in PERMISSION_CATALOG.items()]


def list_roles(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM admin_roles ORDER BY id ASC"
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = _row(r) or {}
        try:
            perms = json.loads(d.get("permissions_json") or "[]")
        except json.JSONDecodeError:
            perms = []
        out.append(
            {
                "id": d["id"],
                "role_key": d["role_key"],
                "display_name": d.get("display_name") or "",
                "description": d.get("description") or "",
                "permissions": perms if isinstance(perms, list) else [],
                "created_at": d.get("created_at"),
                "updated_at": d.get("updated_at"),
            }
        )
    return out


def get_role_by_key(conn: sqlite3.Connection, role_key: str) -> dict[str, Any] | None:
    for r in list_roles(conn):
        if r["role_key"] == role_key:
            return r
    return None


def update_role_permissions(
    conn: sqlite3.Connection,
    role_key: str,
    permissions: list[str],
) -> dict[str, Any] | None:
    allowed = set(ALL_PERMISSIONS)
    cleaned = [p for p in permissions if p in allowed]
    now = _now()
    conn.execute(
        """
        UPDATE admin_roles
        SET permissions_json = ?, updated_at = ?
        WHERE role_key = ?
        """,
        (json.dumps(cleaned, ensure_ascii=False), now, role_key),
    )
    return get_role_by_key(conn, role_key)


def user_permissions(conn: sqlite3.Connection, user_id: int) -> list[str]:
    rows = conn.execute(
        """
        SELECT r.permissions_json
        FROM admin_user_roles ur
        JOIN admin_roles r ON r.id = ur.role_id
        WHERE ur.user_id = ?
        """,
        (int(user_id),),
    ).fetchall()
    bag: set[str] = set()
    for r in rows:
        try:
            items = json.loads(r["permissions_json"] or "[]")
        except json.JSONDecodeError:
            items = []
        if isinstance(items, list):
            bag.update(str(x) for x in items)
    return sorted(bag)


def user_roles(conn: sqlite3.Connection, user_id: int) -> list[str]:
    rows = conn.execute(
        """
        SELECT r.role_key
        FROM admin_user_roles ur
        JOIN admin_roles r ON r.id = ur.role_id
        WHERE ur.user_id = ?
        ORDER BY r.role_key
        """,
        (int(user_id),),
    ).fetchall()
    return [str(r["role_key"]) for r in rows]


def public_user(conn: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
    uid = int(row["id"])
    return {
        "id": uid,
        "username": row["username"],
        "display_name": row.get("display_name") or "",
        "enabled": bool(row.get("enabled")),
        "roles": user_roles(conn, uid),
        "permissions": user_permissions(conn, uid),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def get_user_by_username(
    conn: sqlite3.Connection, username: str
) -> dict[str, Any] | None:
    r = conn.execute(
        "SELECT * FROM admin_users WHERE username = ?",
        ((username or "").strip(),),
    ).fetchone()
    return _row(r)


def get_user_by_id(conn: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    r = conn.execute(
        "SELECT * FROM admin_users WHERE id = ?", (int(user_id),)
    ).fetchone()
    return _row(r)


def authenticate(
    conn: sqlite3.Connection, username: str, password: str
) -> dict[str, Any] | None:
    row = get_user_by_username(conn, username)
    if not row or not row.get("enabled"):
        return None
    if not verify_password(password, row.get("password_hash") or ""):
        return None
    return public_user(conn, row)


def list_users(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM admin_users ORDER BY id ASC"
    ).fetchall()
    return [public_user(conn, _row(r) or {}) for r in rows]


def create_user(
    conn: sqlite3.Connection,
    *,
    username: str,
    password: str,
    display_name: str = "",
    role_keys: list[str] | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    uname = (username or "").strip()
    if not uname:
        raise ValueError("username 不能为空")
    if not (password or "").strip():
        raise ValueError("password 不能为空")
    if get_user_by_username(conn, uname):
        raise ValueError(f"用户已存在: {uname}")
    now = _now()
    cur = conn.execute(
        """
        INSERT INTO admin_users(
            username, password_hash, display_name, enabled, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            uname,
            hash_password(password),
            (display_name or "").strip(),
            1 if enabled else 0,
            now,
            now,
        ),
    )
    uid = int(cur.lastrowid)
    keys = role_keys if role_keys is not None else [ROLE_VIEWER]
    set_user_roles(conn, uid, keys)
    row = get_user_by_id(conn, uid)
    return public_user(conn, row or {"id": uid, "username": uname})


def set_user_roles(
    conn: sqlite3.Connection, user_id: int, role_keys: list[str]
) -> None:
    conn.execute("DELETE FROM admin_user_roles WHERE user_id = ?", (int(user_id),))
    for key in role_keys:
        r = conn.execute(
            "SELECT id FROM admin_roles WHERE role_key = ?",
            ((key or "").strip(),),
        ).fetchone()
        if r is None:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO admin_user_roles(user_id, role_id) VALUES (?, ?)",
            (int(user_id), int(r["id"])),
        )


def update_user(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    display_name: str | None = None,
    enabled: bool | None = None,
    password: str | None = None,
    role_keys: list[str] | None = None,
) -> dict[str, Any] | None:
    row = get_user_by_id(conn, user_id)
    if not row:
        return None
    now = _now()
    dn = row.get("display_name") or ""
    if display_name is not None:
        dn = display_name.strip()
    en = int(row.get("enabled") or 0)
    if enabled is not None:
        en = 1 if enabled else 0
    ph = row.get("password_hash") or ""
    if password is not None and password.strip():
        ph = hash_password(password.strip())
    conn.execute(
        """
        UPDATE admin_users
        SET display_name = ?, enabled = ?, password_hash = ?, updated_at = ?
        WHERE id = ?
        """,
        (dn, en, ph, now, int(user_id)),
    )
    if role_keys is not None:
        set_user_roles(conn, user_id, role_keys)
    fresh = get_user_by_id(conn, user_id)
    return public_user(conn, fresh or row)


def count_users_with_role(conn: sqlite3.Connection, role_key: str) -> int:
    row = conn.execute(
        """
        SELECT COUNT(*) AS n
        FROM admin_user_roles ur
        JOIN admin_roles r ON r.id = ur.role_id
        JOIN admin_users u ON u.id = ur.user_id
        WHERE r.role_key = ? AND u.enabled = 1
        """,
        ((role_key or "").strip(),),
    ).fetchone()
    return int(row["n"] if row else 0)


def user_has_role(conn: sqlite3.Connection, user_id: int, role_key: str) -> bool:
    return role_key in user_roles(conn, int(user_id))


def delete_user(conn: sqlite3.Connection, user_id: int) -> bool:
    """删除用户；若是最后一个启用的 admin 则拒绝。"""
    uid = int(user_id)
    if user_has_role(conn, uid, ROLE_ADMIN):
        if count_users_with_role(conn, ROLE_ADMIN) <= 1:
            raise ValueError("不能删除最后一个管理员账号")
    cur = conn.execute("DELETE FROM admin_users WHERE id = ?", (uid,))
    return int(cur.rowcount or 0) > 0


def ensure_not_demote_last_admin(
    conn: sqlite3.Connection,
    user_id: int,
    *,
    role_keys: list[str] | None,
    enabled: bool | None,
) -> None:
    """禁止取消最后一个启用 admin 的角色或禁用。"""
    uid = int(user_id)
    if not user_has_role(conn, uid, ROLE_ADMIN):
        return
    if count_users_with_role(conn, ROLE_ADMIN) > 1:
        return
    if enabled is False:
        raise ValueError("不能禁用最后一个管理员账号")
    if role_keys is not None and ROLE_ADMIN not in role_keys:
        raise ValueError("不能移除最后一个管理员的 admin 角色")
