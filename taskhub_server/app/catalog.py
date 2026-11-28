# -*- coding: utf-8 -*-
"""设备 / 店铺 / 子账号目录（管理端 CRUD）。

创建调度任务时可引用：选店铺写入 payload 的 shop/销售店铺，选设备做路由。
"""

from __future__ import annotations

# sqlite3：
import sqlite3

# re：生成 shop_key。
import re

# uuid：兜底 key。
import uuid

# datetime：
from datetime import datetime, timezone

# typing：
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _row(d: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(d) if d is not None else None


def _slug(text: str) -> str:
    raw = (text or "").strip()
    s = re.sub(r"\s+", "-", raw)
    s = re.sub(r"[^\w\-一-龥]+", "", s, flags=re.UNICODE)
    return (s or f"shop-{uuid.uuid4().hex[:8]}")[:64]


# ----- devices -----


def list_devices(
    conn: sqlite3.Connection, *, enabled_only: bool = False
) -> list[dict[str, Any]]:
    if enabled_only:
        rows = conn.execute(
            "SELECT * FROM devices WHERE enabled = 1 ORDER BY device_id"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM devices ORDER BY device_id"
        ).fetchall()
    return [
        {
            "id": r["id"],
            "device_id": r["device_id"],
            "display_name": r["display_name"] or r["device_id"],
            "note": r["note"] or "",
            "enabled": bool(r["enabled"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def get_device(conn: sqlite3.Connection, device_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM devices WHERE device_id = ?", ((device_id or "").strip(),)
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "device_id": row["device_id"],
        "display_name": row["display_name"] or row["device_id"],
        "note": row["note"] or "",
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_device(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    display_name: str = "",
    note: str = "",
    enabled: bool = True,
) -> dict[str, Any]:
    did = (device_id or "").strip()
    if not did:
        raise ValueError("device_id 不能为空")
    if get_device(conn, did):
        raise ValueError(f"设备已存在: {did}")
    now = _now()
    conn.execute(
        """
        INSERT INTO devices(device_id, display_name, note, enabled, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            did,
            (display_name or "").strip() or did,
            (note or "").strip(),
            1 if enabled else 0,
            now,
            now,
        ),
    )
    return get_device(conn, did) or {"device_id": did}


def update_device(
    conn: sqlite3.Connection,
    device_id: str,
    *,
    display_name: str | None = None,
    note: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    cur = get_device(conn, device_id)
    if not cur:
        return None
    now = _now()
    conn.execute(
        """
        UPDATE devices SET display_name = ?, note = ?, enabled = ?, updated_at = ?
        WHERE device_id = ?
        """,
        (
            (display_name if display_name is not None else cur["display_name"]),
            (note if note is not None else cur["note"]),
            (
                (1 if enabled else 0)
                if enabled is not None
                else (1 if cur["enabled"] else 0)
            ),
            now,
            (device_id or "").strip(),
        ),
    )
    return get_device(conn, device_id)


def delete_device(conn: sqlite3.Connection, device_id: str) -> bool:
    cur = conn.execute(
        "DELETE FROM devices WHERE device_id = ?", ((device_id or "").strip(),)
    )
    return int(cur.rowcount or 0) > 0


# ----- shops + accounts -----


def _shop_public(row: dict[str, Any], accounts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "shop_key": row["shop_key"],
        "name": row["name"],
        "channel": row.get("channel") or "",
        "platform": row.get("platform") or "",
        "note": row.get("note") or "",
        "enabled": bool(row.get("enabled", 1)),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "accounts": accounts if accounts is not None else [],
    }


def list_accounts(
    conn: sqlite3.Connection, shop_id: int, *, enabled_only: bool = False
) -> list[dict[str, Any]]:
    if enabled_only:
        rows = conn.execute(
            """
            SELECT * FROM shop_accounts
            WHERE shop_id = ? AND enabled = 1
            ORDER BY account_name
            """,
            (shop_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM shop_accounts
            WHERE shop_id = ?
            ORDER BY account_name
            """,
            (shop_id,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "shop_id": r["shop_id"],
            "account_name": r["account_name"],
            "login_id": r["login_id"] or "",
            "note": r["note"] or "",
            "enabled": bool(r["enabled"]),
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def get_shop_by_key(
    conn: sqlite3.Connection, shop_key: str, *, with_accounts: bool = True
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM shops WHERE shop_key = ?", ((shop_key or "").strip(),)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    acc = list_accounts(conn, int(d["id"])) if with_accounts else []
    return _shop_public(d, acc)


def get_shop_by_id(
    conn: sqlite3.Connection, shop_id: int, *, with_accounts: bool = True
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM shops WHERE id = ?", (int(shop_id),)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    acc = list_accounts(conn, int(d["id"])) if with_accounts else []
    return _shop_public(d, acc)


def list_shops(
    conn: sqlite3.Connection,
    *,
    enabled_only: bool = False,
    with_accounts: bool = True,
) -> list[dict[str, Any]]:
    if enabled_only:
        rows = conn.execute(
            "SELECT * FROM shops WHERE enabled = 1 ORDER BY name"
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM shops ORDER BY name").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        acc = (
            list_accounts(conn, int(d["id"]), enabled_only=enabled_only)
            if with_accounts
            else []
        )
        out.append(_shop_public(d, acc))
    return out


def create_shop(
    conn: sqlite3.Connection,
    *,
    name: str,
    shop_key: str = "",
    channel: str = "",
    platform: str = "",
    note: str = "",
    enabled: bool = True,
) -> dict[str, Any]:
    title = (name or "").strip()
    if not title:
        raise ValueError("店铺名称不能为空")
    key = (shop_key or "").strip() or _slug(title)
    if get_shop_by_key(conn, key, with_accounts=False):
        raise ValueError(f"shop_key 已存在: {key}")
    now = _now()
    cur = conn.execute(
        """
        INSERT INTO shops(shop_key, name, channel, platform, note, enabled, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            key,
            title,
            (channel or "").strip(),
            (platform or "").strip(),
            (note or "").strip(),
            1 if enabled else 0,
            now,
            now,
        ),
    )
    return get_shop_by_id(conn, int(cur.lastrowid)) or {"shop_key": key, "name": title}


def update_shop(
    conn: sqlite3.Connection,
    shop_key: str,
    *,
    name: str | None = None,
    channel: str | None = None,
    platform: str | None = None,
    note: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    cur = get_shop_by_key(conn, shop_key, with_accounts=False)
    if not cur:
        return None
    now = _now()
    conn.execute(
        """
        UPDATE shops SET name = ?, channel = ?, platform = ?, note = ?,
            enabled = ?, updated_at = ?
        WHERE shop_key = ?
        """,
        (
            name if name is not None else cur["name"],
            channel if channel is not None else cur["channel"],
            platform if platform is not None else cur["platform"],
            note if note is not None else cur["note"],
            (
                (1 if enabled else 0)
                if enabled is not None
                else (1 if cur["enabled"] else 0)
            ),
            now,
            (shop_key or "").strip(),
        ),
    )
    return get_shop_by_key(conn, shop_key)


def delete_shop(conn: sqlite3.Connection, shop_key: str) -> bool:
    shop = get_shop_by_key(conn, shop_key, with_accounts=False)
    if not shop:
        return False
    conn.execute("DELETE FROM shop_accounts WHERE shop_id = ?", (shop["id"],))
    cur = conn.execute(
        "DELETE FROM shops WHERE shop_key = ?", ((shop_key or "").strip(),)
    )
    return int(cur.rowcount or 0) > 0


def create_account(
    conn: sqlite3.Connection,
    shop_key: str,
    *,
    account_name: str,
    login_id: str = "",
    note: str = "",
    enabled: bool = True,
) -> dict[str, Any]:
    shop = get_shop_by_key(conn, shop_key, with_accounts=False)
    if not shop:
        raise ValueError(f"店铺不存在: {shop_key}")
    aname = (account_name or "").strip()
    if not aname:
        raise ValueError("子账号名不能为空")
    now = _now()
    try:
        conn.execute(
            """
            INSERT INTO shop_accounts(
                shop_id, account_name, login_id, note, enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                shop["id"],
                aname,
                (login_id or "").strip(),
                (note or "").strip(),
                1 if enabled else 0,
                now,
                now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"子账号已存在: {aname}") from exc
    accounts = list_accounts(conn, int(shop["id"]))
    for a in accounts:
        if a["account_name"] == aname:
            return a
    return {"account_name": aname, "shop_id": shop["id"]}


def update_account(
    conn: sqlite3.Connection,
    account_id: int,
    *,
    account_name: str | None = None,
    login_id: str | None = None,
    note: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM shop_accounts WHERE id = ?", (int(account_id),)
    ).fetchone()
    if not row:
        return None
    now = _now()
    conn.execute(
        """
        UPDATE shop_accounts
        SET account_name = ?, login_id = ?, note = ?, enabled = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            account_name if account_name is not None else row["account_name"],
            login_id if login_id is not None else row["login_id"],
            note if note is not None else row["note"],
            (
                (1 if enabled else 0)
                if enabled is not None
                else int(row["enabled"])
            ),
            now,
            int(account_id),
        ),
    )
    refreshed = conn.execute(
        "SELECT * FROM shop_accounts WHERE id = ?", (int(account_id),)
    ).fetchone()
    r = dict(refreshed)
    return {
        "id": r["id"],
        "shop_id": r["shop_id"],
        "account_name": r["account_name"],
        "login_id": r["login_id"] or "",
        "note": r["note"] or "",
        "enabled": bool(r["enabled"]),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def delete_account(conn: sqlite3.Connection, account_id: int) -> bool:
    cur = conn.execute(
        "DELETE FROM shop_accounts WHERE id = ?", (int(account_id),)
    )
    return int(cur.rowcount or 0) > 0


def ensure_default_catalog(conn: sqlite3.Connection) -> None:
    """空库时写入示例设备与店铺。"""
    if int(conn.execute("SELECT COUNT(*) AS n FROM devices").fetchone()["n"]) == 0:
        create_device(
            conn,
            device_id="waai004",
            display_name="本机-waai004",
            note="示例设备",
            enabled=True,
        )
    if int(conn.execute("SELECT COUNT(*) AS n FROM shops").fetchone()["n"]) == 0:
        shop = create_shop(
            conn,
            shop_key="demo-douyin",
            name="示例店铺",
            channel="抖音",
            platform="doudian",
            note="示例",
            enabled=True,
        )
        create_account(
            conn,
            shop["shop_key"],
            account_name="主账号",
            login_id="",
            note="默认子账号",
            enabled=True,
        )
