# -*- coding: utf-8 -*-
"""网关键值配置（SQLite）。

"""

from __future__ import annotations

# json：value_json。
import json

# sqlite3：
import sqlite3

# typing：
from typing import Any

from .store import _now



def ensure_settings_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hub_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL
        )
        """
    )


def get_setting(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT value_json FROM hub_settings WHERE key = ?",
        (key,),
    ).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row["value_json"] or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def set_setting(
    conn: sqlite3.Connection, key: str, value: dict[str, Any]
) -> dict[str, Any]:
    now = _now()
    body = json.dumps(value, ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO hub_settings(key, value_json, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            value_json = excluded.value_json,
            updated_at = excluded.updated_at
        """,
        (key, body, now),
    )
    return dict(value)
