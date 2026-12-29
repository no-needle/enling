# -*- coding: utf-8 -*-
"""设备 / 店铺 / 账号目录（管理端 CRUD）。

账号字段：account_name（登录账号）、password（平台密码）、login_id（手机号，API 亦作 phone）。
创建调度任务时可引用：选店铺写入 payload 的 shop/销售店铺，选设备做路由。
"""

from __future__ import annotations

# json：rpa_meta。
import json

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

from .db import heartbeat_timeout_sec


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_iso(ts: str | None) -> datetime | None:
    raw = (ts or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_fresh(ts: str | None, *, timeout_sec: int | None = None) -> bool:
    dt = _parse_iso(ts)
    if dt is None:
        return False
    limit = int(timeout_sec if timeout_sec is not None else heartbeat_timeout_sec())
    age = (datetime.now(timezone.utc) - dt).total_seconds()
    return age <= float(limit)


def _row(d: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(d) if d is not None else None


def _slug(text: str) -> str:
    raw = (text or "").strip()
    s = re.sub(r"\s+", "-", raw)
    s = re.sub(r"[^\w\-一-龥]+", "", s, flags=re.UNICODE)
    return (s or f"shop-{uuid.uuid4().hex[:8]}")[:64]


# ----- devices -----


def _device_public(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    try:
        meta = json.loads(d.get("rpa_meta_json") or "{}")
    except json.JSONDecodeError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    device_hb = d.get("device_heartbeat_at")
    rpa_hb = d.get("rpa_heartbeat_at")
    return {
        "id": d["id"],
        "device_id": d["device_id"],
        "max_concurrency": int(d.get("max_concurrency") or 3),
        "ip_address": d.get("ip_address") or "",
        "mesh_node_id": d.get("mesh_node_id") or "",
        "display_name": d.get("display_name") or d["device_id"],
        "note": d.get("note") or "",
        "enabled": bool(d.get("enabled", 1)),
        "device_heartbeat_at": device_hb,
        "rpa_heartbeat_at": rpa_hb,
        "rpa_service": d.get("rpa_service") or "",
        "rpa_meta": meta,
        "device_online": _is_fresh(device_hb),
        "rpa_online": _is_fresh(rpa_hb),
        "heartbeat_timeout_sec": heartbeat_timeout_sec(),
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
    }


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
    return [_device_public(r) for r in rows]


def get_device(conn: sqlite3.Connection, device_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM devices WHERE device_id = ?", ((device_id or "").strip(),)
    ).fetchone()
    if not row:
        return None
    return _device_public(row)


def create_device(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    display_name: str = "",
    max_concurrency: int = 3,
    ip_address: str = "",
    mesh_node_id: str = "",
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
        INSERT INTO devices(device_id, display_name, max_concurrency, ip_address, mesh_node_id, note, enabled, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            did,
            (display_name or "").strip() or did,
            max_concurrency,
            ip_address,
            mesh_node_id.strip(),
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
    max_concurrency: int | None = None,
    ip_address: str | None = None,
    mesh_node_id: str | None = None,
    note: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    cur = get_device(conn, device_id)
    if not cur:
        return None
    now = _now()
    conn.execute(
        """
        UPDATE devices SET display_name = ?, max_concurrency = ?, ip_address = ?, mesh_node_id = ?, note = ?, enabled = ?, updated_at = ?
        WHERE device_id = ?
        """,
        (
            (display_name if display_name is not None else cur["display_name"]),
            max_concurrency if max_concurrency is not None else cur["max_concurrency"],
            ip_address if ip_address is not None else cur["ip_address"],
            mesh_node_id.strip() if mesh_node_id is not None else cur["mesh_node_id"],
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


def ensure_device(
    conn: sqlite3.Connection,
    device_id: str,
    *,
    display_name: str = "",
    note: str = "",
) -> dict[str, Any]:
    """心跳上报时若不存在则自动登记设备。"""
    did = (device_id or "").strip()
    cur = get_device(conn, did)
    if cur:
        return cur
    return create_device(
        conn,
        device_id=did,
        display_name=display_name or did,
        note=note or "auto from heartbeat",
        enabled=True,
    )


def heartbeat_device(
    conn: sqlite3.Connection,
    device_id: str,
    *,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """设备主机心跳（在线探测）。"""
    _ = meta  # 预留扩展；设备级 meta 暂不落库
    did = (device_id or "").strip()
    if not did:
        raise ValueError("device_id 不能为空")
    ensure_device(conn, did)
    now = _now()
    conn.execute(
        """
        UPDATE devices
        SET device_heartbeat_at = ?, updated_at = ?
        WHERE device_id = ?
        """,
        (now, now, did),
    )
    return get_device(conn, did) or {"device_id": did}


def heartbeat_rpa(
    conn: sqlite3.Connection,
    device_id: str,
    *,
    service: str = "scheduler",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """设备上 RPA/调度服务心跳（进程存活探测）。"""
    did = (device_id or "").strip()
    if not did:
        raise ValueError("device_id 不能为空")
    ensure_device(conn, did)
    now = _now()
    svc = (service or "scheduler").strip() or "scheduler"
    conn.execute(
        """
        UPDATE devices
        SET rpa_heartbeat_at = ?, rpa_service = ?, rpa_meta_json = ?, updated_at = ?
        WHERE device_id = ?
        """,
        (
            now,
            svc,
            json.dumps(meta or {}, ensure_ascii=False),
            now,
            did,
        ),
    )
    return get_device(conn, did) or {"device_id": did}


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


def _account_public(
    row: sqlite3.Row | dict[str, Any], *, include_password: bool = False
) -> dict[str, Any]:
    """账号对外结构。

    ``login_id`` 列语义为手机号；同时输出 ``phone``。管理端默认不回传明文密码，
    仅给 ``has_password``；任务注入时可 ``include_password=True``。
    """
    r = dict(row)
    phone = str(r.get("login_id") or "").strip()
    password = str(r.get("password") or "")
    out: dict[str, Any] = {
        "id": r["id"],
        "shop_id": r["shop_id"],
        "account_name": r["account_name"],
        "login_id": phone,
        "phone": phone,
        "has_password": bool(password.strip()),
        "use_fnyunhao": None if r["use_fnyunhao"] is None else bool(r["use_fnyunhao"]),
        "login_device_ids": json.loads(r["login_device_ids_json"]),
        "note": r.get("note") or "",
        "enabled": bool(r["enabled"]),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }
    if include_password:
        out["password"] = password
    return out


def list_accounts(
    conn: sqlite3.Connection,
    shop_id: int,
    *,
    enabled_only: bool = False,
    include_password: bool = False,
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
        _account_public(r, include_password=include_password) for r in rows
    ]


def get_shop_by_key(
    conn: sqlite3.Connection,
    shop_key: str,
    *,
    with_accounts: bool = True,
    include_account_password: bool = False,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM shops WHERE shop_key = ?", ((shop_key or "").strip(),)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    acc = (
        list_accounts(
            conn, int(d["id"]), include_password=include_account_password
        )
        if with_accounts
        else []
    )
    return _shop_public(d, acc)


def get_shop_by_id(
    conn: sqlite3.Connection,
    shop_id: int,
    *,
    with_accounts: bool = True,
    include_account_password: bool = False,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM shops WHERE id = ?", (int(shop_id),)
    ).fetchone()
    if not row:
        return None
    d = dict(row)
    acc = (
        list_accounts(
            conn, int(d["id"]), include_password=include_account_password
        )
        if with_accounts
        else []
    )
    return _shop_public(d, acc)


def list_shops(
    conn: sqlite3.Connection,
    *,
    enabled_only: bool = False,
    with_accounts: bool = True,
    include_account_password: bool = False,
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
            list_accounts(
                conn,
                int(d["id"]),
                enabled_only=enabled_only,
                include_password=include_account_password,
            )
            if with_accounts
            else []
        )
        out.append(_shop_public(d, acc))
    return out


def _check_shop_identity(
    conn: sqlite3.Connection, title: str, channel: str, *, exclude_id: int = 0
) -> None:
    """在管理端写锁内查重，避免同一渠道有多条精确匹配，导致任务无法确定账号。"""
    if not title:
        raise ValueError("店铺名称不能为空")
    # 旧编辑接口曾保留首尾空格；查重也要覆盖这些记录。停用的店铺仍可重新启用。
    duplicate = conn.execute(
        "SELECT 1 FROM shops WHERE TRIM(channel) = ? AND TRIM(name) = ? AND id <> ? LIMIT 1",
        (channel, title, exclude_id),
    ).fetchone()
    if duplicate:
        raise ValueError(f"该渠道下店铺已存在：{channel or '未填写渠道'} / {title}")


def _auto_shop_key(conn: sqlite3.Connection, title: str, channel: str) -> str:
    """优先沿用旧版店名编号；仅在撞号时为编号追加渠道，不改变业务店名。"""
    base = _slug(title)
    if not get_shop_by_key(conn, base, with_accounts=False):
        return base
    # 为渠道和序号预留空间，否则长店名截到 64 字后仍会撞号。手填编号也可能占用候选值。
    tag = _slug(channel)[:32] if channel else "shop"
    suffix = f"_{tag}"
    serial = 1
    while True:
        key = base[:64 - len(suffix)] + suffix
        if not get_shop_by_key(conn, key, with_accounts=False):
            return key
        serial += 1
        suffix = f"_{tag}_{serial}"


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
    channel = (channel or "").strip()
    _check_shop_identity(conn, title, channel)
    key = (shop_key or "").strip()
    if not key:
        key = _auto_shop_key(conn, title, channel)
    elif get_shop_by_key(conn, key, with_accounts=False):
        # 外部任务可能直接引用手填编号，不能在冲突时悄悄替换。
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
            channel,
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
    # 部分更新也必须按合并后的组合查重。只改备注或启用状态时，允许维护历史重名记录。
    title = name.strip() if name is not None else cur["name"]
    channel = channel.strip() if channel is not None else cur["channel"]
    if (title, channel) != (cur["name"], cur["channel"]):
        _check_shop_identity(conn, title, channel, exclude_id=cur["id"])
    now = _now()
    conn.execute(
        """
        UPDATE shops SET name = ?, channel = ?, platform = ?, note = ?,
            enabled = ?, updated_at = ?
        WHERE shop_key = ?
        """,
        (
            title,
            channel,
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


def _validate_login_devices(conn: sqlite3.Connection, device_ids: list[str]) -> None:
    """绑定设备必须已登记且启用，空值表示交由任务自行选择设备。"""
    for device_id in device_ids:
        device = get_device(conn, device_id)
        if not device or not device["enabled"]:
            raise ValueError(f"登录设备不存在或未启用: {device_id}")


def _resolve_phone(*, phone: str | None = None, login_id: str | None = None) -> str:
    """API 可传 phone 或 login_id；phone 优先。"""
    for raw in (phone, login_id):
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            return text
    return ""


def create_account(
    conn: sqlite3.Connection,
    shop_key: str,
    *,
    account_name: str,
    login_id: str = "",
    phone: str | None = None,
    password: str = "",
    use_fnyunhao: bool | None = None,
    login_device_ids: list[str] | None = None,
    note: str = "",
    enabled: bool = True,
) -> dict[str, Any]:
    shop = get_shop_by_key(conn, shop_key, with_accounts=False)
    if not shop:
        raise ValueError(f"店铺不存在: {shop_key}")
    aname = (account_name or "").strip()
    if not aname:
        raise ValueError("账号名不能为空")
    devices = list(dict.fromkeys(value.strip() for value in login_device_ids or [] if value.strip()))
    _validate_login_devices(conn, devices)
    phone_value = _resolve_phone(phone=phone, login_id=login_id)
    now = _now()
    try:
        conn.execute(
            """
            INSERT INTO shop_accounts(
                shop_id, account_name, login_id, password,
                use_fnyunhao, login_device_ids_json, note, enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                shop["id"],
                aname,
                phone_value,
                password or "",
                use_fnyunhao,
                json.dumps(devices),
                (note or "").strip(),
                1 if enabled else 0,
                now,
                now,
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError(f"账号已存在: {aname}") from exc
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
    phone: str | None = None,
    password: str | None = None,
    reset_sms_provider: bool = False,
    use_fnyunhao: bool | None = None,
    login_device_ids: list[str] | None = None,
    note: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM shop_accounts WHERE id = ?", (int(account_id),)
    ).fetchone()
    if not row:
        return None
    previous_devices = json.loads(row["login_device_ids_json"])
    devices = previous_devices
    if login_device_ids is not None:
        devices = list(dict.fromkeys(value.strip() for value in login_device_ids if value.strip()))
        _validate_login_devices(conn, [device for device in devices if device not in previous_devices])
    # phone / login_id 任一显式传入则更新手机号；都未传则保留。
    if phone is not None or login_id is not None:
        phone_value = _resolve_phone(phone=phone, login_id=login_id)
    else:
        phone_value = row["login_id"]
    # 空字符串表示「不改密码」；非空才覆盖（避免编辑其它字段时误清空）。
    if password is None or password == "":
        password_value = row["password"] if "password" in row.keys() else ""
    else:
        password_value = password
    now = _now()
    conn.execute(
        """
        UPDATE shop_accounts
        SET account_name = ?, login_id = ?, password = ?,
            use_fnyunhao = ?, login_device_ids_json = ?, note = ?, enabled = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            account_name if account_name is not None else row["account_name"],
            phone_value,
            password_value,
            # PATCH 省略字段时保留旧值，显式重置才恢复跟随设备。
            None if reset_sms_provider else (row["use_fnyunhao"] if use_fnyunhao is None else use_fnyunhao),
            json.dumps(devices),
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
    return _account_public(refreshed)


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
            phone="",
            note="默认账号",
            enabled=True,
        )
