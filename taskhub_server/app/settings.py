# -*- coding: utf-8 -*-
"""网关键值配置（SQLite）。

TEMP: ``queue_mode`` 控制 Worker 拉 /dispatch 还是 /tasks；
渠道队列退役后可删本键及相关 API / 总览开关。
"""

from __future__ import annotations

# json：value_json。
import json

# sqlite3：
import sqlite3

# typing：
from typing import Any

from .store import _now

# TEMP: product queue mode — remove when /tasks retired
SETTING_QUEUE_MODE = "queue_mode"
MODE_DISPATCH = "dispatch"
MODE_PRODUCT = "product"
VALID_QUEUE_MODES = (MODE_DISPATCH, MODE_PRODUCT)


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


def default_queue_mode() -> dict[str, Any]:
    return {
        "mode": MODE_DISPATCH,
        "product_channel": "",
        "product_shop": "",
    }


def get_queue_mode(conn: sqlite3.Connection) -> dict[str, Any]:
    """返回规范化后的队列模式配置。"""
    raw = get_setting(conn, SETTING_QUEUE_MODE) or {}
    out = default_queue_mode()
    mode = str(raw.get("mode") or MODE_DISPATCH).strip().lower()
    if mode not in VALID_QUEUE_MODES:
        mode = MODE_DISPATCH
    out["mode"] = mode
    out["product_channel"] = str(raw.get("product_channel") or "").strip()
    out["product_shop"] = str(raw.get("product_shop") or "").strip()
    return out


def set_queue_mode(
    conn: sqlite3.Connection,
    *,
    mode: str,
    product_channel: str = "",
    product_shop: str = "",
) -> dict[str, Any]:
    """校验并写入；product 模式必须带 channel/shop。"""
    m = (mode or "").strip().lower()
    if m not in VALID_QUEUE_MODES:
        raise ValueError(f"mode 必须是 {VALID_QUEUE_MODES} 之一，收到: {mode!r}")
    ch = (product_channel or "").strip()
    shop = (product_shop or "").strip()
    if m == MODE_PRODUCT:
        if not ch or not shop:
            raise ValueError("渠道队列模式必须填写 product_channel 与 product_shop")
    payload = {
        "mode": m,
        "product_channel": ch,
        "product_shop": shop,
    }
    set_setting(conn, SETTING_QUEUE_MODE, payload)
    return payload
