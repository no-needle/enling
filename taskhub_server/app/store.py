# -*- coding: utf-8 -*-
"""双队列业务逻辑，复用 SQLite 和 MySQL 的事务连接。

商品队列按 channel+shop 排队；设备调度按 device_id 排队。
取任务用「最早一条排队中 → 执行中」；空队列由路由层长轮询。
"""

from __future__ import annotations

# json：payload / env_packages / extra 序列化。
import json

# sqlite3：类型标注。
import sqlite3

# uuid：生成 task_id。
import uuid

# datetime：ISO 时间戳与租约。
from datetime import datetime, timedelta, timezone

# typing：
from typing import Any

from . import task_logs
from apps.collection_jobs import BROWSER_COLLECTORS, COLLECTION_JOBS, COLLECTORS, CONSUMERS, JOB_CHANNELS, PAGE_JOBS
from .db import (
    STATUS_FAIL,
    STATUS_IMPORTED,
    STATUS_OK,
    STATUS_PAUSED,
    STATUS_PREP_RETRY,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SCHEDULED,
    STATUS_SKIPPED,
    STATUS_WAIT_UPSTREAM,
    lease_seconds,
    max_run_seconds,
)
from .schedule_util import (
    format_iso,
    next_cron_after,
    resolve_expires_at,
    resolve_initial_schedule,
    utc_now,
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _new_task_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


# ----- 商品队列 -----


def create_product_task(
    conn: sqlite3.Connection,
    *,
    channel: str,
    shop: str,
    link_no: str = "",
    record_id: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tid = _new_task_id("prod")
    now = _now()
    conn.execute(
        """
        INSERT INTO product_tasks(
            task_id, channel, shop, link_no, record_id, consumer,
            status, error, note, extra_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, '', ?, '', '', ?, ?, ?)
        """,
        (
            tid,
            channel.strip(),
            shop.strip(),
            (link_no or "").strip(),
            (record_id or "").strip(),
            STATUS_QUEUED,
            json.dumps(extra or {}, ensure_ascii=False),
            now,
            now,
        ),
    )
    return get_product_by_id(conn, tid) or {"task_id": tid}


def get_product_by_id(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM product_tasks WHERE task_id = ?", (task_id,)
    ).fetchone()
    return _product_public(_row_to_dict(row))


def _product_public(d: dict[str, Any] | None) -> dict[str, Any] | None:
    if not d:
        return None
    extra = {}
    try:
        extra = json.loads(d.get("extra_json") or "{}")
    except json.JSONDecodeError:
        extra = {}
    out = {
        "task_id": d["task_id"],
        "channel": d["channel"],
        "shop": d["shop"],
        "link_no": d.get("link_no") or "",
        "record_id": d.get("record_id") or "",
        "consumer": d.get("consumer") or "",
        "status": d["status"],
        "error": d.get("error") or "",
        "leased_until": d.get("leased_until"),
        "run_id": d.get("run_id") or "",
        "note": d.get("note") or "",
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
    }
    if isinstance(extra, dict):
        for k, v in extra.items():
            out.setdefault(k, v)
    return out


def reclaim_expired_product_leases(conn: sqlite3.Connection) -> int:
    """超时或无租约的「执行中」商品任务打回「排队中」。

    无 ``leased_until`` 的旧行用 ``updated_at`` 超过一个租约时长判断，
    这样升级前卡死的任务也能被下一轮领取捞回来。
    """
    now = _now()
    cutoff = format_iso(utc_now() - timedelta(seconds=lease_seconds()))
    cur = conn.execute(
        """
        UPDATE product_tasks
        SET status = ?, consumer = '', leased_until = NULL, run_id = '',
            error = '', updated_at = ?
        WHERE status = ?
          AND (
            (leased_until IS NOT NULL AND leased_until < ?)
            OR ((leased_until IS NULL OR leased_until = '') AND updated_at < ?)
          )
        """,
        (STATUS_QUEUED, now, STATUS_RUNNING, now, cutoff),
    )
    return int(cur.rowcount or 0)


def take_product_task(
    conn: sqlite3.Connection,
    *,
    channel: str,
    shop: str,
    consumer: str,
) -> dict[str, Any] | None:
    """原子取一条排队中商品任务，并写上租约和本次 run_id。"""
    reclaim_expired_product_leases(conn)
    ch, sh = channel.strip(), shop.strip()
    row = conn.execute(
        """
        SELECT * FROM product_tasks
        WHERE channel = ? AND shop = ? AND status = ?
        ORDER BY id ASC LIMIT 1
        """,
        (ch, sh, STATUS_QUEUED),
    ).fetchone()
    if row is None:
        return None
    tid = row["task_id"]
    now = _now()
    run_id = uuid.uuid4().hex
    leased_until = format_iso(utc_now() + timedelta(seconds=lease_seconds()))
    updated = conn.execute(
        """
        UPDATE product_tasks
        SET status = ?, consumer = ?, leased_until = ?, run_id = ?, updated_at = ?
        WHERE task_id = ? AND status = ?
        """,
        (
            STATUS_RUNNING,
            (consumer or "").strip(),
            leased_until,
            run_id,
            now,
            tid,
            STATUS_QUEUED,
        ),
    )
    # rowcount 只统计本次 UPDATE，避免把已被其他连接导入的任务再次领走。
    if updated.rowcount != 1:
        return None
    return get_product_by_id(conn, tid)


def ack_product_task(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    ok: bool,
    error: str = "",
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """只把「执行中」推进到终态。

    带 ``run_id`` 时必须与当前领取批次一致，避免租约回收后旧 Worker 覆盖新一轮。
    未带 ``run_id`` 仍允许结束当前执行中（管理端取消等旧调用）。
    """
    current = get_product_by_id(conn, task_id)
    if current is None or current.get("status") != STATUS_RUNNING:
        return current
    token = (run_id or "").strip()
    held = str(current.get("run_id") or "")
    if token and (token != held or not current.get("leased_until") or current["leased_until"] <= _now()):
        return current
    now = _now()
    status = STATUS_OK if ok else STATUS_FAIL
    conn.execute(
        """
        UPDATE product_tasks
        SET status = ?, error = ?, leased_until = NULL, updated_at = ?
        WHERE task_id = ? AND status = ?
        """,
        (status, error or "", now, task_id, STATUS_RUNNING),
    )
    return get_product_by_id(conn, task_id)


def list_product_tasks(
    conn: sqlite3.Connection,
    *,
    channel: str | None = None,
    shop: str | None = None,
    status: str | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    args: list[Any] = []
    if channel:
        clauses.append("channel = ?")
        args.append(channel.strip())
    if shop:
        clauses.append("shop = ?")
        args.append(shop.strip())
    if status:
        clauses.append("status = ?")
        args.append(status.strip())
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM product_tasks{where} ORDER BY id DESC LIMIT ?",
        (*args, int(limit)),
    ).fetchall()
    return [x for x in (_product_public(_row_to_dict(r)) for r in rows) if x]


def set_product_status(
    conn: sqlite3.Connection,
    *,
    channel: str,
    shop: str,
    link_no: str,
    status: str,
    note: str = "",
) -> dict[str, Any] | None:
    now = _now()
    conn.execute(
        """
        UPDATE product_tasks
        SET status = ?, note = ?, updated_at = ?
        WHERE channel = ? AND shop = ? AND link_no = ? AND status != ?
        """,
        (
            status.strip(),
            note or "",
            now,
            channel.strip(),
            shop.strip(),
            link_no.strip(),
            STATUS_IMPORTED,
        ),
    )
    row = conn.execute(
        """
        SELECT * FROM product_tasks
        WHERE channel = ? AND shop = ? AND link_no = ?
        ORDER BY id DESC LIMIT 1
        """,
        (channel.strip(), shop.strip(), link_no.strip()),
    ).fetchone()
    return _product_public(_row_to_dict(row))


def requeue_product(
    conn: sqlite3.Connection,
    *,
    channel: str,
    shop: str,
    link_no: str,
) -> dict[str, Any] | None:
    now = _now()
    conn.execute(
        """
        UPDATE product_tasks
        SET status = ?, consumer = '', leased_until = NULL, run_id = '',
            error = '', updated_at = ?
        WHERE channel = ? AND shop = ? AND link_no = ? AND status = ?
        """,
        (
            STATUS_QUEUED,
            now,
            channel.strip(),
            shop.strip(),
            link_no.strip(),
            STATUS_RUNNING,
        ),
    )
    row = conn.execute(
        """
        SELECT * FROM product_tasks
        WHERE channel = ? AND shop = ? AND link_no = ?
        ORDER BY id DESC LIMIT 1
        """,
        (channel.strip(), shop.strip(), link_no.strip()),
    ).fetchone()
    return _product_public(_row_to_dict(row))


def cancel_product(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    return ack_product_task(conn, task_id, ok=False, error="cancelled")


def requeue_product_by_id(
    conn: sqlite3.Connection, task_id: str
) -> dict[str, Any] | None:
    now = _now()
    conn.execute(
        """
        UPDATE product_tasks
        SET status = ?, consumer = '', leased_until = NULL, run_id = '',
            error = '', updated_at = ?
        WHERE task_id = ? AND status IN (?, ?)
        """,
        (STATUS_QUEUED, now, task_id, STATUS_RUNNING, STATUS_FAIL),
    )
    return get_product_by_id(conn, task_id)


# ----- 设备调度 -----


def _account_credential_slice(account: dict[str, Any]) -> dict[str, Any]:
    """任务注入用的账号字段切片（含明文 password）。"""
    return {
        key: account[key]
        for key in (
            "account_name",
            "login_id",
            "phone",
            "password",
            "enabled",
            "login_device_ids",
        )
        if key in account
    }


def _match_channel_shop(shops, name, channel):
    """优先匹配原名，兼容店铺登记时追加的渠道后缀。"""
    name = str(name or "").strip()
    if not name:
        return None
    candidates = [shop for shop in shops if shop["channel"] == channel]
    exact = [shop for shop in candidates if shop["name"] == name]
    if exact or channel not in {"天猫", "抖音", "拼多多"}:
        return exact[0] if len(exact) == 1 else None
    suffix = f"_{channel}"
    # 只接受同渠道唯一匹配，避免把其他店铺的凭据发给任务。
    matches = [
        shop for shop in candidates
        if shop["name"].removesuffix(suffix) == name.removesuffix(suffix)
    ]
    return matches[0] if len(matches) == 1 else None


def _enrich_payload_shop_credentials(
    conn: sqlite3.Connection,
    body: dict[str, Any],
    *,
    shop_key: str = "",
    account_name: str = "",
) -> bool:
    """用店铺库账号刷新 payload.shop_info 密码/手机号。

    返回是否改写了 body。创建与领取任务时都会调用，避免「后配密码、旧快照仍空」
    导致 Worker 误走短信登录。
    """
    from . import catalog

    sk = (shop_key or body.get("shop_key") or "").strip()
    if not sk:
        si0 = body.get("shop_info") if isinstance(body.get("shop_info"), dict) else {}
        sk = str(si0.get("shop_key") or "").strip()
    if not sk:
        return False
    shop = catalog.get_shop_by_key(conn, sk, include_account_password=True)
    if not shop or not shop.get("enabled"):
        return False
    an = (account_name or body.get("account_name") or body.get("子账号") or "").strip()
    catalog_accounts = list(shop.get("accounts") or [])
    by_name = {
        str(a.get("account_name") or "").strip(): a
        for a in catalog_accounts
        if str(a.get("account_name") or "").strip()
    }
    if not by_name:
        return False

    changed = False
    si = body.get("shop_info") if isinstance(body.get("shop_info"), dict) else None
    if si is None:
        if an and an in by_name:
            accounts = [_account_credential_slice(by_name[an])]
        else:
            accounts = [
                _account_credential_slice(a)
                for a in catalog_accounts
                if a.get("enabled")
            ]
        body["shop_info"] = {
            "shop_key": sk,
            "name": shop["name"],
            "channel": shop["channel"],
            "platform": shop["platform"],
            "accounts": accounts,
        }
        return True

    body["shop_info"].setdefault("shop_key", sk)
    accounts = si.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        if an and an in by_name:
            si["accounts"] = [_account_credential_slice(by_name[an])]
        else:
            si["accounts"] = [
                _account_credential_slice(a)
                for a in catalog_accounts
                if a.get("enabled")
            ]
        return True

    for acc in accounts:
        if not isinstance(acc, dict):
            continue
        name = str(acc.get("account_name") or "").strip()
        src = by_name.get(name)
        if not src:
            continue
        for key in ("password", "login_id", "phone", "enabled", "login_device_ids"):
            if key not in src:
                continue
            new_val = src[key]
            # 账号改绑或解绑后，Worker 也必须收到最新设备列表，空数组表示已解除限制。
            # 密码只覆盖空快照，避免改变本次任务明确提供的登录信息。
            if key == "password":
                if str(new_val or "").strip() and not str(acc.get("password") or "").strip():
                    acc["password"] = new_val
                    changed = True
            elif key == "login_device_ids" and acc.get(key) != new_val:
                acc[key] = new_val
                changed = True
            elif key not in acc or acc.get(key) in (None, ""):
                acc[key] = new_val
                changed = True
    return changed


def _publish_account_name(payload, shop):
    """优先按任务指定的账号分配设备，仅在启用账号唯一时自动选择。"""
    name = str(payload.get("account_name") or payload.get("子账号") or "").strip()
    enabled = [a["account_name"] for a in (shop or {}).get("accounts") or [] if a.get("enabled")]
    return name or (enabled[0] if len(enabled) == 1 else "")


# 关系只由服务端在创建和回报事务中登记。用户编辑参数或复制任务时不能借此加入其他组。
# 普通任务重试沿用组号，周期入口按日志批次分组，便于上一轮的飞书任务跨轮继续执行。
def _start_workflow(conn, tid, job, body, run_key=""):
    if body.get("_workflow_name"):
        name = body["_workflow_name"]
        # 首次领取把计划预留的组号转给本轮，后续轮次各自生成独立组号。
        if run_key and conn.execute(
            "UPDATE workflow_members SET run_key=? WHERE task_id=? AND run_key=''",
            (run_key, tid),
        ).rowcount:
            return
    elif job in COLLECTORS:
        name = COLLECTORS[job]["name"]
    elif job == "feishu_link_split":
        name = "飞书链接裂变与商品上架"
    elif job == "feishu_prepare_product":
        name = f"飞书准备与商品上架 · {body.get('platform', '')}"
    elif body.get("_downstream_config") or body.get("fanout"):
        name = f"{job} 联动任务"
    elif job == "doudian_publish":
        name = "抖店上架与审核"
    else:
        return
    wid = f"wf-{utc_now():%Y%m%d}-{uuid.uuid4().hex[:16]}"
    conn.execute("INSERT INTO workflow_members VALUES (?,?,?,?,?)", (tid, run_key, wid, name[:255], ""))


def _link_workflow(conn, parent, child, latest):
    tid = parent["task_id"]
    key = latest["id"] if parent["schedule_type"] == "cron" and latest else ""
    # 兼容升级前已排队的入口。下游本身也可能具有派生能力，始终继承最初的组号。
    if not conn.execute("SELECT 1 FROM workflow_members WHERE task_id=? AND run_key=?", (tid, key)).fetchone():
        _start_workflow(conn, tid, parent["job"], json.loads(parent["payload_json"]), key)
    conn.execute("DELETE FROM workflow_members WHERE task_id=?", (child,))
    conn.execute("""INSERT INTO workflow_members
        SELECT ?, '', workflow_id, workflow_name, ? FROM workflow_members WHERE task_id=? AND run_key=?""",
        (child, tid, tid, key))


def _restore_workflows(conn):
    # 旧周期计划只留最后一次下游编号，不能据此推断历史批次。普通任务按创建顺序恢复多级关系。
    parents = conn.execute("""
        SELECT task_id, job, schedule_type, payload_json FROM dispatch_tasks
        WHERE schedule_type <> 'cron' AND instr(payload_json, '"downstream_task_id') > 0
        ORDER BY id
    """).fetchall()
    for parent in parents:
        try:
            body = json.loads(parent["payload_json"])
        except (ValueError, TypeError):
            continue
        if not isinstance(body, dict):
            continue
        branches = body.get("downstream_task_ids")
        children = list(branches.values()) if isinstance(branches, dict) else []
        children.append(body.get("downstream_task_id"))
        for child in children:
            if not isinstance(child, str) or not child or child == parent["task_id"]:
                continue
            # 仅双向引用且未分组的子任务可恢复，不按店铺、时间或批次猜测关系。
            target = conn.execute("""
                SELECT payload_json FROM dispatch_tasks t WHERE task_id=? AND schedule_type <> 'cron'
                AND NOT EXISTS (SELECT 1 FROM workflow_members w WHERE w.task_id=t.task_id)
            """, (child,)).fetchone()
            if not target:
                continue
            try:
                payload = json.loads(target["payload_json"])
            except (ValueError, TypeError):
                continue
            if isinstance(payload, dict) and payload.get("upstream_task_id") == parent["task_id"]:
                _link_workflow(conn, parent, child, None)


# 仅拆分流程的子任务含 item_count。上一轮未收尾时不重复派发下一轮。
_ACTIVE_STEPS = """
    SELECT 1 FROM workflow_members w JOIN dispatch_tasks child ON child.task_id=w.task_id
    WHERE w.upstream_task_id=dispatch_tasks.task_id
    AND json_extract(child.payload_json, '$.item_count') IS NOT NULL
    AND child.status IN ('等待上游','计划中','排队中','执行中','已暂停','等待重试')
"""


def _existing_entry(conn, job, shop, account, kind, expr, body):
    # 管理端创建事务已持有写锁。排除运行时补充的凭据和执行设备，保留业务日期和筛选差异。
    def identity(data):
        return {k: v for k, v in data.items() if k not in {
            "_workflow_name", "shop_info", "downstream_task_ids", "task_id", "run_device_id", "子账号", "account_name"}}

    candidates = conn.execute(f"""
        SELECT task_id,payload_json FROM dispatch_tasks
        WHERE job=? AND shop_key=? AND account_name=? AND schedule_type=? AND schedule_expr=?
        AND (status IN ('计划中','排队中','执行中','已暂停','等待重试') OR EXISTS ({_ACTIVE_STEPS}))
        ORDER BY id DESC
    """, (job, shop, account, kind, expr.strip())).fetchall()
    for candidate in candidates:
        if identity(json.loads(candidate["payload_json"])) == identity(body):
            return dict(get_dispatch_by_id(conn, candidate["task_id"]), deduplicated=True)
    return None


def create_dispatch_task(
    conn: sqlite3.Connection,
    *,
    job: str,
    payload: dict[str, Any] | None = None,
    env_packages: list[str] | None = None,
    device_id: str = "",
    device_ids: list[str] | None = None,
    assign_device: bool | None = None,
    priority: int = 0,
    schedule_type: str = "immediate",
    schedule_expr: str = "",
    shop_key: str = "",
    account_name: str = "",
    expires_at: str | None = None,
    expire_in_sec: int | None = None,
    expire_preset: str | None = None,
    _derived: bool = False,
) -> dict[str, Any]:
    """创建调度任务。

    :param assign_device: True 必须指定设备；False 表示不手动指定，仍继承账号绑定。
    :param shop_key / account_name: 可选，写入任务并注入 payload 店铺字段。
    :param priority: 越大越先被 take。
    :param schedule_type: immediate | once_at | cron
    :param expires_at / expire_in_sec / expire_preset: 过期；缺省永不过期。
    """
    from . import catalog

    tid = _new_task_id("disp")
    now = _now()
    pkgs = [str(x).strip() for x in (env_packages or []) if str(x).strip()]
    # 单设备继续使用旧路由键，多设备保存为独立列表，避免把多个 ID 拼成一个。
    candidates = list(dict.fromkeys(d.strip() for d in (device_ids or [device_id]) if d.strip()))
    if assign_device is False:
        candidates = []
    if assign_device is True and not candidates:
        raise ValueError("请至少指定一台运行设备")
    sk = (shop_key or "").strip()
    an = (account_name or "").strip()
    expire_iso = resolve_expires_at(
        expires_at=expires_at,
        expire_in_sec=expire_in_sec,
        expire_preset=expire_preset,
    )
    body = dict(payload or {})
    if not _derived:
        if job in PAGE_JOBS:
            raise ValueError("分页应用只允许由采集任务自动创建")
        for field in ("_dag", "_workflow_name", "_split", "_waiting", "_paginate"):
            body.pop(field, None)
        if "fanout" in body:
            _validate_fanout(conn, job, body)
    if job in COLLECTION_JOBS:
        # 不信任从历史任务复制来的身份。飞书只读快照，不应持有快手账号和设备限制。
        for field in ("shop_info", "accounts", "password", "login_id", "phone", "downstream_task_ids"):
            body.pop(field, None)
        sk = sk or str(body.get("shop_key") or "").strip()
        if not sk:
            raise ValueError("采集或同步任务必须选择店铺")
        body["shop_key"] = sk
        if job in CONSUMERS:
            an = ""
            body.pop("account_name", None)
            body.pop("子账号", None)
    if not sk and job == "tmall_publish":
        # 历史渠道任务可能只有店名。创建下游时补上正式路由键。
        info = body.get("shop_info")
        info = info if isinstance(info, dict) else {}
        sk = str(body.get("shop_key") or info.get("shop_key") or "").strip()
        if not sk:
            name = info.get("name") or body.get("shop")
            registered = _match_channel_shop(catalog.list_shops(conn), name, "天猫")
            if registered and registered["enabled"]:
                sk = registered["shop_key"]
    if sk:
        # 注入任务时带上平台密码，供 Worker 账号密码登录；管理端列表仍脱敏。
        shop = catalog.get_shop_by_key(conn, sk, include_account_password=True)
        if not shop or not shop.get("enabled"):
            raise ValueError(f"店铺不存在或未启用: {sk}")
        body.setdefault("shop", shop["name"])
        body.setdefault("销售店铺", shop["name"])
        if shop.get("channel"):
            body.setdefault("销售渠道", shop["channel"])
        # 只选店铺时，单一启用账号可确定登录身份。多账号不能随意挑第一条。
        if job in COLLECTION_JOBS and shop["channel"] not in JOB_CHANNELS[job]:
            raise ValueError("店铺渠道与采集应用不匹配")
        if job in COLLECTORS:
            an = an or _publish_account_name(body, shop)
            if not an:
                raise ValueError("请明确选择一个启用的采集账号")
            body["account_name"] = body["子账号"] = an
            for flag in COLLECTORS[job]["children"]:
                if not isinstance(body.setdefault(flag, True), bool):
                    raise ValueError(f"{flag} 必须是布尔值")
        if not an and job in {"doudian_publish", "tmall_publish", "pdd_publish"}:
            an = _publish_account_name(body, shop)
        if an:
            names = {a["account_name"] for a in shop.get("accounts") or []}
            enabled = {
                a["account_name"]
                for a in (shop.get("accounts") or [])
                if a.get("enabled")
            }
            if an not in names:
                raise ValueError(f"账号不属于该店铺: {an}")
            if an not in enabled:
                raise ValueError(f"账号未启用: {an}")
            account = next(a for a in shop["accounts"] if a["account_name"] == an)
            allowed_devices = account["login_device_ids"]
            if allowed_devices and any(device not in allowed_devices for device in candidates):
                raise ValueError("指定设备不在该账号的登录设备列表中")
            body.setdefault("子账号", an)
            body.setdefault("account_name", an)
        # 无论 payload 是否已带 shop_info（飞书准备/渠道复制快照），都按库刷新密码。
        # 否则账号后补密码时旧任务仍空密码，会误走短信登录。
        if job not in COLLECTION_JOBS:
            _enrich_payload_shop_credentials(conn, body, shop_key=sk, account_name=an)
    elif an:
        raise ValueError("指定账号时必须同时选择店铺")

    # 这里仅保存手动约束。账号设备由列表和领取查询实时读取，避免改绑时新旧名单互相排斥。
    did = candidates[0] if len(candidates) == 1 else ""
    multi_devices = candidates if len(candidates) > 1 else []
    body["run_device_id"] = candidates
    status, next_run = resolve_initial_schedule(schedule_type, schedule_expr)
    kind = (schedule_type or "immediate").strip().lower()
    if kind in ("immediate", "now", "立即"):
        kind = "immediate"
    elif kind in ("once_at", "at", "定点", "once"):
        kind = "once_at"
    elif kind in ("cron", "crontab"):
        kind = "cron"
    if not _derived and (job in COLLECTORS or body.get("fanout")):
        existing = _existing_entry(conn, job, sk, an, kind, schedule_expr or "", body)
        if existing:
            return existing
    conn.execute(
        """
        INSERT INTO dispatch_tasks(
            task_id, device_id, device_ids_json, job, payload_json, env_packages_json,
            priority, schedule_type, schedule_expr, next_run_at, expires_at,
            shop_key, account_name,
            status, error, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', ?, ?)
        """,
        (
            tid,
            did,
            json.dumps(multi_devices),
            job.strip(),
            json.dumps(body, ensure_ascii=False),
            json.dumps(pkgs, ensure_ascii=False),
            int(priority),
            kind,
            (schedule_expr or "").strip(),
            next_run,
            expire_iso,
            sk,
            an,
            status,
            now,
            now,
        ),
    )
    if kind != "cron" and not _derived:
        _start_workflow(conn, tid, job, body)
    return get_dispatch_by_id(conn, tid) or {"task_id": tid}


def create_feishu_preparation(
    conn: sqlite3.Connection,
    *,
    platform: str = "doudian",
    **downstream: Any,
) -> dict[str, Any]:
    """创建 Worker 侧飞书准备任务（``feishu_prepare_product``），并把下游上架配置挂进
    ``_downstream_config``；真正取数由 ``apps.feishu.prepare_product`` 执行。

    ``platform``：``doudian`` / ``pdd`` / ``tmall``。天猫准备会额外加载 ``doudian``
    包 env（规格表常落在 ``DOUDIAN_FEISHU_SPEC_TABLE``）。
    """
    from apps.feishu.prepare_product import JOB_NAME as PREPARE_PRODUCT_JOB

    payload = downstream["payload"]
    previous = payload.get("channel_task")
    reference = dict(previous) if isinstance(previous, dict) else {}
    business = payload.get("task_param")
    business = business if isinstance(business, dict) else {}
    for key in ("record_id", "link_no", "channel", "shop"):
        value = next(
            (candidate.strip() for candidate in (payload.get(key), business.get(key), reference.get(key))
             if isinstance(candidate, str) and candidate.strip()),
            "",
        )
        if value:
            reference[key] = value
    if not isinstance(reference.get("record_id"), str) or not reference["record_id"].strip():
        raise ValueError("飞书准备需要有效的 record_id")

    # 用户设置的计划从准备节点开始。上架拿到商品数据后立即执行，沿用同一个过期时刻。
    schedule = {
        key: downstream.pop(key)
        for key in ("schedule_type", "schedule_expr", "expires_at", "expire_in_sec", "expire_preset")
        if key in downstream
    }
    # 准备节点只接收商品引用，需提前从原始参数确定账号并留给下游。
    # 固定身份但不复制设备快照，让下游创建时重新检查最新绑定。
    if downstream.get("shop_key") and not str(downstream.get("account_name") or "").strip():
        from . import catalog

        shop = catalog.get_shop_by_key(conn, downstream["shop_key"].strip())
        account = _publish_account_name(payload, shop)
        if account:
            downstream["account_name"] = account
    routing = {
        key: downstream[key]
        for key in ("device_id", "device_ids", "assign_device", "shop_key", "account_name")
        if key in downstream
    }
    env_packages = list(downstream.get("env_packages") or [])
    plat = (platform or "doudian").strip() or "doudian"
    if not env_packages:
        env_packages = [plat]
    if plat not in env_packages:
        env_packages = [plat] + env_packages
    if plat == "tmall" and "doudian" not in env_packages:
        env_packages.append("doudian")
    return create_dispatch_task(
        conn,
        job=PREPARE_PRODUCT_JOB,
        env_packages=list(env_packages),
        **schedule,
        **routing,
        priority=downstream.get("priority", 0),
        payload={
            "platform": plat,
            "source": reference,
            "_downstream_config": {
                "task": downstream,
                "inherit_expires_at": True,
                "result_key": "task_param",
                "target_key": "task_param",
            },
        },
    )


# 任务只保存手动约束。店铺键、店内账号名都有唯一索引，关联当前绑定不会重复计算任务条数。
# 运行批次单独记录实际执行者，后续改绑不会改写历史执行设备。
_DISPATCH_WITH_TIMING = f"""
    SELECT t.*, run.started_at AS started_at, run.finished_at AS finished_at,
           run.output_summary, run.id AS output_run_id,
           COALESCE(route_account.login_device_ids_json, t.device_ids_json) AS route_ids_json,
           CASE WHEN t.status = '执行中' THEN t.consumer
                WHEN t.status IN ('成功', '失败', '已跳过', '计划中', '等待重试') THEN COALESCE(run.device_id, '')
                ELSE '' END AS executed_device_id,
           MAX(0, run.finished_at - run.started_at) AS duration_sec
    FROM dispatch_tasks AS t
    LEFT JOIN shops AS route_shop ON t.device_id = '' AND t.device_ids_json = '[]'
        AND t.account_name != '' AND route_shop.shop_key = t.shop_key
    LEFT JOIN shop_accounts AS route_account ON route_account.shop_id = route_shop.id
        AND route_account.account_name = t.account_name
    LEFT JOIN dispatch_log_runs AS run ON run.id = (
        SELECT id FROM dispatch_log_runs
        WHERE task_id = t.task_id
        ORDER BY {task_logs.LATEST_RUN_ORDER} LIMIT 1
    )
"""


def get_dispatch_by_id(
    conn: sqlite3.Connection, task_id: str
) -> dict[str, Any] | None:
    row = conn.execute(
        f"{_DISPATCH_WITH_TIMING} WHERE t.task_id = ?", (task_id,)
    ).fetchone()
    return _dispatch_public(_row_to_dict(row))


def _dispatch_public(d: dict[str, Any] | None) -> dict[str, Any] | None:
    if not d:
        return None
    try:
        payload = json.loads(d.get("payload_json") or "{}")
    except json.JSONDecodeError:
        payload = {}
    try:
        pkgs = json.loads(d.get("env_packages_json") or "[]")
    except json.JSONDecodeError:
        pkgs = []
    if not isinstance(payload, dict):
        payload = {}
    if not isinstance(pkgs, list):
        pkgs = []
    did = (d.get("device_id") or "").strip()
    # 旧任务也统一展示运行设备。租约回收会清空 consumer，避免留下过期路由。
    devices = json.loads(d.get("route_ids_json") or "[]") or ([did] if did else [])
    # 兼容只读 device_id 的旧客户端，单台候选设备仍按原格式返回，不写回调度约束。
    if len(devices) == 1:
        did = devices[0]
    consumer = (d.get("consumer") or "").strip()
    payload["run_device_id"] = devices or ([consumer] if consumer else [])
    if payload.get("prepared_upstream_task_id"):
        # 旧任务的双字段在接口侧收敛为 task_param。
        old_params = payload.pop("task_params", None)
        if old_params is not None:
            payload.setdefault("task_param", old_params)
    source = payload.get("channel_task")
    if isinstance(source, dict):
        # 任务标识和路由信息在外层，业务对象按原结构传递。旧引用继续供 Worker 兼容读取。
        for key in ("record_id", "link_no", "channel", "shop"):
            payload.setdefault(key, source.get(key))
        payload["task_id"] = d["task_id"]
        payload["source_task_id"] = source.get("task_id") or payload.get("legacy_source_id")
        payload.setdefault("task_param", {key: value for key, value in source.items() if key != "task_id"})
    return {
        "task_id": d["task_id"],
        "output_summary": d.get("output_summary"),
        "output_run_id": d.get("output_run_id"),
        "device_id": did,
        "device_ids": devices,
        # 实际执行设备来自运行记录，不回填调度约束，重跑时仍可由其他设备领取。
        "executed_device_id": d.get("executed_device_id") or "",
        "assign_device": bool(devices),
        "job": d["job"],
        "payload": payload,
        "env_packages": pkgs,
        "priority": int(d.get("priority") or 0),
        "schedule_type": d.get("schedule_type") or "immediate",
        "schedule_expr": d.get("schedule_expr") or "",
        "next_run_at": d.get("next_run_at"),
        "started_at": d.get("started_at"),
        "finished_at": d.get("finished_at"),
        "duration_sec": d.get("duration_sec"),
        "expires_at": d.get("expires_at"),
        "consumer": d.get("consumer") or "",
        "leased_until": d.get("leased_until"),
        "shop_key": d.get("shop_key") or "",
        "account_name": d.get("account_name") or "",
        "status": ({"cancel_requested": "取消中", "restart_requested": "重启中"}.get(d.get("error"), STATUS_RUNNING)
                   if d["status"] == STATUS_RUNNING else d["status"]),
        "error": d.get("error") or "",
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
    }


def expire_due_dispatch(conn: sqlite3.Connection) -> int:
    """任务 expires_at 到期：标失败 error=expired（含执行中，对齐 cancel）。"""
    now = _now()
    rows = conn.execute(
        """
        SELECT task_id, status FROM dispatch_tasks
        WHERE expires_at IS NOT NULL
          AND expires_at != ''
          AND expires_at <= ?
          AND status IN (?, ?, ?, ?)
        """,
        (
            now,
            STATUS_SCHEDULED,
            STATUS_QUEUED,
            STATUS_RUNNING,
            STATUS_PAUSED,
        ),
    ).fetchall()
    if not rows:
        return 0
    running_ids = [
        str(r["task_id"]) for r in rows if r["status"] == STATUS_RUNNING
    ]
    cur = conn.execute(
        """
        UPDATE dispatch_tasks
        SET status = ?, error = 'expired',
            consumer = '', leased_until = NULL, updated_at = ?
        WHERE expires_at IS NOT NULL
          AND expires_at != ''
          AND expires_at <= ?
          AND status IN (?, ?, ?, ?)
        """,
        (
            STATUS_FAIL,
            now,
            now,
            STATUS_SCHEDULED,
            STATUS_QUEUED,
            STATUS_RUNNING,
            STATUS_PAUSED,
        ),
    )
    for tid in running_ids:
        task_logs.finish_interrupted(conn, tid, "已过期")
    return int(cur.rowcount or 0)


def reclaim_expired_leases(conn: sqlite3.Connection) -> int:
    """回收卡死的「执行中」为「排队中」（或取消未确认 → 失败）。

    与商品队列对齐：无 ``leased_until`` 时用 ``updated_at`` 超过一个租约窗口兜底。
    另：最新执行批次已超过 ``max_run_seconds`` 时强制回收，避免无限续租占死设备。

    顺序必须是：先按任务行选出并改状态，再关执行日志。
    若先 ``mark_timeouts`` 再要求 ``finished_at IS NULL``，最长时长分支会在
    「租约仍有效」时把任务漏掉，出现日志已超时、任务仍执行中。
    """
    now = _now()
    stale_updated_before = format_iso(utc_now() - timedelta(seconds=lease_seconds()))
    started_before = utc_now().timestamp() - max_run_seconds()
    # 最长时长只看 started_at，不看 finished_at：日志是否已关闭不影响任务回收。
    stale_where = f"""
        status = ?
          AND (
            (leased_until IS NOT NULL AND leased_until != '' AND leased_until < ?)
            OR ((leased_until IS NULL OR leased_until = '') AND updated_at < ?)
            OR EXISTS (
              SELECT 1 FROM dispatch_log_runs r
              WHERE r.task_id = dispatch_tasks.task_id
                AND r.id = (
                  SELECT id FROM dispatch_log_runs
                  WHERE task_id = dispatch_tasks.task_id
                  ORDER BY {task_logs.LATEST_RUN_ORDER} LIMIT 1
                )
                AND r.started_at < ?
            )
          )
    """
    stale_params = (STATUS_RUNNING, now, stale_updated_before, started_before)
    task_ids = [
        str(row["task_id"])
        for row in conn.execute(
            f"SELECT task_id FROM dispatch_tasks WHERE {stale_where}",
            stale_params,
        ).fetchall()
    ]
    if not task_ids:
        return 0

    placeholders = ",".join("?" * len(task_ids))
    cur = conn.execute(
        f"""
        UPDATE dispatch_tasks
        SET status = CASE WHEN error IN ('cancel_requested', 'restart_requested') THEN '失败' ELSE ? END,
            consumer = '', leased_until = NULL,
            error = CASE WHEN error = 'cancel_requested' THEN '取消未获设备确认，请核验执行结果'
                         WHEN error = 'restart_requested' THEN '重启未获设备确认，请核验执行结果' ELSE '' END,
            updated_at = ?
        WHERE task_id IN ({placeholders})
          AND status = ?
        """,
        (STATUS_QUEUED, now, *task_ids, STATUS_RUNNING),
    )
    # 任务已改完再关日志，避免筛选条件与日志收尾互相踩踏。
    task_logs.mark_timeouts_for_tasks(conn, task_ids)
    return int(cur.rowcount or 0)


def renew_dispatch_lease(
    conn: sqlite3.Connection,
    task_id: str,
    run_id: str,
) -> dict[str, Any] | None:
    """延长当前领取批次的租约。run_id 不符、超最长执行时长或已不在执行中则不改。"""
    tid = (task_id or "").strip()
    rid = (run_id or "").strip()
    if not tid or not rid:
        return None
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM dispatch_tasks WHERE task_id = ?", (tid,)
        ).fetchone()
        latest = conn.execute(
            "SELECT id, started_at FROM dispatch_log_runs "
            f"WHERE task_id=? ORDER BY {task_logs.LATEST_RUN_ORDER} LIMIT 1",
            (tid,),
        ).fetchone()
        now_dt = utc_now()
        run_too_long = False
        if latest is not None and latest["started_at"] is not None:
            try:
                run_too_long = float(latest["started_at"]) < (
                    now_dt.timestamp() - max_run_seconds()
                )
            except (TypeError, ValueError):
                run_too_long = False
        if (
            row is None
            or row["status"] != STATUS_RUNNING
            or row["error"] in ("cancel_requested", "restart_requested")
            or not latest
            or latest["id"] != rid
            or not row["leased_until"]
            or row["leased_until"] <= _now()
            or (row["expires_at"] and row["expires_at"] <= _now())
            or run_too_long
        ):
            conn.commit()
            return None
        until = format_iso(now_dt + timedelta(seconds=lease_seconds()))
        conn.execute(
            """
            UPDATE dispatch_tasks
            SET leased_until = ?, updated_at = ?
            WHERE task_id = ? AND status = ?
            """,
            (until, _now(), tid, STATUS_RUNNING),
        )
        out = get_dispatch_by_id(conn, tid)
        if out is not None:
            out["run_id"] = rid
            out["renewed"] = True
        conn.commit()
        return out
    except Exception:
        conn.rollback()
        raise


def renew_product_lease(
    conn: sqlite3.Connection,
    task_id: str,
    run_id: str,
) -> dict[str, Any] | None:
    """延长商品任务当前 run_id 的租约。批次不符则不改。"""
    tid = (task_id or "").strip()
    rid = (run_id or "").strip()
    if not tid or not rid:
        return None
    row = get_product_by_id(conn, tid)
    if (
        row is None
        or row.get("status") != STATUS_RUNNING
        or str(row.get("run_id") or "") != rid
        or not row.get("leased_until")
        or row["leased_until"] <= _now()
    ):
        return None
    until = format_iso(utc_now() + timedelta(seconds=lease_seconds()))
    conn.execute(
        """
        UPDATE product_tasks
        SET leased_until = ?, updated_at = ?
        WHERE task_id = ? AND status = ? AND run_id = ?
        """,
        (until, _now(), tid, STATUS_RUNNING, rid),
    )
    updated = get_product_by_id(conn, tid)
    if updated is not None:
        updated["renewed"] = True
    return updated


def promote_due_dispatch(conn: sqlite3.Connection) -> int:
    """把到期的「计划中」任务晋级为「排队中」。返回晋级数。"""
    now = _now()
    cur = conn.execute(
        """
        UPDATE dispatch_tasks
        SET status = ?, updated_at = ?
        WHERE status = ?
          AND next_run_at IS NOT NULL
          AND next_run_at <= ?
        """,
        (STATUS_QUEUED, now, STATUS_SCHEDULED, now),
    )
    return int(cur.rowcount or 0)


def maintenance_dispatch(conn: sqlite3.Connection) -> dict[str, int]:
    """后台维护：任务过期取消 + 回收租约 + 晋级到期计划；自行事务。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        # 先过期（含执行中），再租约回收，避免过期执行中被误回收排队。
        n_expired = expire_due_dispatch(conn)
        n_reclaim = reclaim_expired_leases(conn)
        n_product = reclaim_expired_product_leases(conn)
        n_promote = promote_due_dispatch(conn)
        conn.commit()
        return {
            "expired": n_expired,
            "reclaimed": n_reclaim,
            "product_reclaimed": n_product,
            "promoted": n_promote,
        }
    except Exception:
        conn.rollback()
        raise


def _json_has_device(conn, column: str, device_sql: str = "?") -> str:
    """按字符串匹配设备数组。这里拼接的是本模块固定的 SQL 字段。

    SQLite 通过 json_each 展开数组；MySQL 用 JSON_QUOTE 保证纯数字设备 ID 仍按字符串查询。
    """
    if getattr(conn, "dialect", "") == "mysql":
        return f"JSON_CONTAINS({column}, JSON_QUOTE({device_sql}))"
    return f"{device_sql} IN (SELECT value FROM json_each({column}))"


# 独立审核只读取原设备保存的会话并请求发布记录，不占用 Chrome。
# 按普通应用计入设备和全局并发，仍由原设备查询和核对回执。
DOUDIAN_REVIEW_JOB = "doudian_publish_check"
_REVIEW_INTERVAL = timedelta(seconds=30)
_PUBLISH_JOBS = ("doudian_publish", "tmall_publish", "pdd_publish")
_BROWSER_JOBS = _PUBLISH_JOBS + BROWSER_COLLECTORS


def _saturated_jobs(conn, device_id: str) -> tuple[list[str], bool, bool]:
    """在同一个领单事务内分别统计全局应用占用和当前设备占用，取消未完成仍计数。"""
    rows = conn.execute(
        """SELECT t.job, COUNT(*) AS active_count, COALESCE(MAX(a.max_concurrency), 1) AS capacity,
                  SUM(CASE WHEN t.consumer = ? THEN 1 ELSE 0 END) AS local_count
           FROM dispatch_tasks t LEFT JOIN apps a ON a.job_name = t.job
           WHERE t.status = ? GROUP BY t.job""",
        (device_id, STATUS_RUNNING),
    ).fetchall()
    blocked = set()
    ordinary = 0
    for item in rows:
        # 同一应用的名额由所有设备共享，浏览器互斥只影响正在使用它的机器。
        if item["active_count"] >= item["capacity"]:
            blocked.add(item["job"])
        if item["job"] in _BROWSER_JOBS:
            if item["local_count"]:
                blocked.update(_BROWSER_JOBS)
        else:
            ordinary += item["local_count"]
    # 多种普通应用合计也只能用八个位置，最后一个位置保留给浏览器。
    # 在领单事务内统计所有应用，调低上限只暂停新领取，不影响正在续租的任务。
    from . import catalog

    device = conn.execute(
        "SELECT max_concurrency, rpa_meta_json, rpa_heartbeat_at FROM devices WHERE device_id=?", (device_id,)
    ).fetchone()
    # 未上报能力的旧 Worker 也先跳过裂变。过滤发生在选取任务之前，避免队首阻塞其他应用。
    try:
        meta = json.loads(device["rpa_meta_json"] or "{}") if device else {}
    except (TypeError, ValueError):
        meta = {}
    if (not isinstance(meta, dict) or meta.get("feishu_link_split_ready") is not True
            or not catalog._is_fresh(device["rpa_heartbeat_at"])):
        blocked.add("feishu_link_split")
    capacity = device["max_concurrency"] if device else 3
    return sorted(blocked), ordinary >= 8, sum(row["local_count"] for row in rows) >= capacity


def take_dispatch_task(
    conn: sqlite3.Connection,
    *,
    device_id: str,
    lease_sec: int | None = None,
    plugins_only: bool = False,
) -> dict[str, Any] | None:
    """原子领取：BEGIN IMMEDIATE + 仅当 status=排队中 时占坑。

    同一 task 同一时刻只会被一个消费者拿到；失败争用则换下一条重试。
    本函数自行 commit/rollback，调用方勿再包事务。
    """
    did = (device_id or "").strip()
    if not did:
        raise ValueError("device_id 不能为空")
    secs = int(lease_sec if lease_sec is not None else lease_seconds())
    conn.execute("BEGIN IMMEDIATE")
    try:
        expire_due_dispatch(conn)
        reclaim_expired_leases(conn)
        promote_due_dispatch(conn)
        now = _now()
        leased_until = format_iso(utc_now() + timedelta(seconds=secs))
        # 领取时读取子账号的设备列表，修改绑定后对尚未领取的任务即时生效。
        # 写事务只保护单条任务的领取，任务实际执行在 Worker 上，不占用数据库锁。
        # 争用时换下一条，最多试若干次
        # 在排序和 LIMIT 之前跳过满额应用，让排在准备任务后面的上架任务也能被领取。
        blocked, browser_only, full = _saturated_jobs(conn, did)
        if full:
            conn.commit()
            return None
        available = "AND job NOT IN (" + ",".join("?" for _ in blocked) + ")" if blocked else ""
        if browser_only:
            available += " AND job IN (" + ",".join("?" for _ in _BROWSER_JOBS) + ")"
            blocked.extend(_BROWSER_JOBS)
        # 按设备实际安装的版本过滤插件，条件必须早于 LIMIT，防止不兼容任务堵住普通队列。
        from .routers.plugins import ready
        version_expr = "json_extract(payload_json, '$._plugin_version')"
        if getattr(conn, "dialect", "") == "mysql":
            version_expr = f"JSON_UNQUOTE({version_expr})"
        # 轻量版没有内置业务脚本，必须在 LIMIT 前排除普通任务。没有可用插件时恒不匹配。
        choices = ["1=0" if plugins_only else "substr(job,1,7) <> 'plugin_'"]
        for item in ready(did):
            choices.append(f"(job=? AND COALESCE({version_expr},?)=?)")
            blocked.extend([item["id"],item["version"],item["version"]])
        available += " AND (" + " OR ".join(choices) + ")"
        route_allowed = _json_has_device(conn, "device_ids_json")
        # 同一平台账号跨设备互斥，放在 LIMIT 前，避免首条被占用阻塞其他账号。
        for collector in COLLECTORS:
            available += """ AND (job <> ? OR NOT EXISTS (
                SELECT 1 FROM dispatch_tasks busy WHERE busy.status=? AND busy.job=?
                AND busy.shop_key=dispatch_tasks.shop_key AND busy.account_name=dispatch_tasks.account_name))"""
            blocked.extend((collector, STATUS_RUNNING, collector))
        account_allowed = _json_has_device(conn, "account.login_device_ids_json", "device.device_id")
        array_length = "JSON_LENGTH" if getattr(conn, "dialect", "") == "mysql" else "json_array_length"
        for _ in range(8):
            row = conn.execute(
                f"""
                SELECT * FROM dispatch_tasks
                WHERE status = ?
                  AND job NOT IN ('doudian_prepare_feishu', 'legacy_channel_copy')
                  AND (schedule_type <> 'cron' OR NOT EXISTS ({_ACTIVE_STEPS}))
                  {available}
                  AND (device_id = '' OR device_id = ?)
                  AND (device_ids_json = '[]' OR {route_allowed})
                  AND (next_run_at IS NULL OR next_run_at <= ?)
                  AND NOT EXISTS (
                      SELECT 1 FROM shops AS shop
                      JOIN shop_accounts AS account ON account.shop_id = shop.id
                      WHERE shop.shop_key = dispatch_tasks.shop_key
                        AND account.account_name = dispatch_tasks.account_name
                        AND {array_length}(account.login_device_ids_json) > 0
                        AND NOT EXISTS (
                            SELECT 1 FROM devices AS device
                            WHERE device.device_id = ? AND device.enabled = 1 AND {account_allowed}
                        )
                  )
                ORDER BY manual_run DESC, (device_id = ? OR device_ids_json != '[]') DESC, priority DESC, id ASC
                LIMIT 1
                """,
                (STATUS_QUEUED, *blocked, did, did, now, did, did),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            tid = row["task_id"]
            # 不改 device_id（路由键）：空=任意设备；指定设备保持原值。
            # 实际领取方写在 consumer，避免回收后无法再被其它设备领取。
            cur = conn.execute(
                """
                UPDATE dispatch_tasks
                SET status = ?, consumer = ?, manual_run = 0,
                    leased_until = ?, updated_at = ?
                WHERE task_id = ? AND status = ?
                """,
                (
                    STATUS_RUNNING,
                    did,
                    leased_until,
                    now,
                    tid,
                    STATUS_QUEUED,
                ),
            )
            if int(cur.rowcount or 0) == 1:
                run_id = uuid.uuid4().hex
                # 与网关 utc_now 对齐，便于单测与「最长执行时长」用同一时钟判定。
                task_logs.start(
                    conn, tid, run_id, did, started_at=utc_now().timestamp()
                )
                # 领取瞬间按店铺库补齐空密码，避免旧 shop_info 快照导致误走短信。
                try:
                    body = json.loads(row["payload_json"] or "{}")
                except json.JSONDecodeError:
                    body = {}
                if row["schedule_type"] == "cron":
                    _start_workflow(conn, tid, row["job"], body, run_id)
                changed = row["job"] not in COLLECTION_JOBS and isinstance(body, dict) and _enrich_payload_shop_credentials(
                    conn,
                    body,
                    shop_key=str(row["shop_key"] or ""),
                    account_name=str(row["account_name"] or ""),
                )
                # 周期上架的每轮商品独立。清除上一轮审核链接，避免直接成功时仍显示上轮的下游。
                # 已创建的审核任务保留自己的 upstream_task_id 和商品回执，继续按原计划执行。
                if (row["job"] == "doudian_publish" and row["schedule_type"] == "cron"
                        and isinstance(body, dict) and not body.get("_downstream_config")
                        and "downstream_task_id" in body):
                    del body["downstream_task_id"]
                    changed = True
                if changed:
                    conn.execute(
                        "UPDATE dispatch_tasks SET payload_json = ?, updated_at = ? "
                        "WHERE task_id = ?",
                        (json.dumps(body, ensure_ascii=False), now, tid),
                    )
                out = get_dispatch_by_id(conn, tid)
                out["run_id"] = run_id
                conn.commit()
                return out
        conn.commit()
        return None
    except Exception:
        conn.rollback()
        raise


def _review_downstream_config(row, body, receipt, finished):
    """将实际提交回执映射到原 Worker 的定时审核任务，复用通用下游创建与幂等逻辑。"""
    # 商品 ID 可能超过 JavaScript 安全整数范围，在服务端始终用十进制字符串核对。
    product_id = str(receipt.get("product_id") or "").strip() if isinstance(receipt, dict) else ""
    if not product_id.isascii() or not product_id.isdigit() or not product_id.strip("0"):
        raise ValueError("抖店提交回执缺少有效商品 ID，无法生成审核任务，请核对原商品")
    payload = dict(body)
    # 保留店铺、登录和回写设置。回执已含实际商品时不再复制整份飞书参数，避免使用过期快照。
    for key in ("task_id", "upstream_task_id", "downstream_task_id", "prepared_upstream_task_id",
                "channel_task", "do_submit", "force_republish", "review_retry", "_downstream_config"):
        payload.pop(key, None)
    if receipt.get("product"):
        payload.pop("task_param", None)
        payload.pop("task_params", None)
    # 上架阶段已查过一次，后续重试从同一进度继续，保留首次确认审核中、首次查询异常等信息。
    if isinstance(receipt.get("progress"), dict):
        payload["review_retry"] = receipt["progress"]
    return {
        "result_key": "pending_review", "target_key": "pending_review",
        "task": {
            "job": DOUDIAN_REVIEW_JOB, "payload": payload, "env_packages": ["doudian"],
            "assign_device": True, "device_id": row["consumer"], "priority": row["priority"],
            "shop_key": row["shop_key"], "account_name": row["account_name"],
            # 平台已经收单，后续审核独立计时，不能沿用上架任务可能即将到期的截止时间。
            "schedule_type": "once_at", "schedule_expr": format_iso(finished + _REVIEW_INTERVAL),
        },
    }


def _reschedule_dispatch(conn, tid, body, latest, finished, retry_at, error="", message=None):
    """同一事务内释放设备、保留进度并结束本轮日志，下次领取仍是原任务 ID。"""
    conn.execute(
        """UPDATE dispatch_tasks SET status = ?, error = ?, next_run_at = ?,
           consumer = '', leased_until = NULL, updated_at = ?, payload_json = ? WHERE task_id = ?""",
        (STATUS_SCHEDULED, error, format_iso(retry_at), format_iso(finished), json.dumps(body, ensure_ascii=False), tid),
    )
    out = get_dispatch_by_id(conn, tid)
    if latest:
        task_logs.finish(conn, latest["id"], out, status="等待重试", message=message, finished_at=finished.timestamp())
        out = get_dispatch_by_id(conn, tid)
    conn.commit()
    return out


def _output_fields(value):
    """飞书关联属性可能再次包含附件或账号对象，逐层过滤授权字段。"""
    if isinstance(value, list):
        return [_output_fields(item) for item in value]
    if isinstance(value, dict):
        hidden = ("token", "password", "secret", "cookie", "authorization", "密码", "令牌")
        return {key: _output_fields(item) for key, item in value.items()
                if key.lower() not in ("extra", "shop_info", "accounts", "login_id", "phone")
                and not any(word in key.lower() for word in hidden)}
    return value


def _business_output(job, body, result, ok):
    """流程执行成功与商品审核通过是两个独立结论。禁止把完整账号或浏览器报告当成输出。"""
    if job == "feishu_query_records":
        return {"执行结果": "飞书查询完成" if ok else "飞书查询失败", "查询条数": result.get("total"),
                "已生成任务数": len(body.get("downstream_task_ids", {})) if ok else 0}
    if body.get("fanout") and ok:
        return {"执行结果": "已生成子任务", "任务数": len(body.get("downstream_task_ids", {}))}
    if job in COLLECTION_JOBS:
        return {"执行结果": COLLECTION_JOBS[job]["name"] + ("成功" if ok else "失败"),
                **{k: result[k] for k in ("batch_id", "total", "counts", "day", "page", "created", "updated", "dry_run") if k in result}}
    if job == "feishu_prepare_product":
        product = result.get("task_param")
        if not ok:
            return {"执行结果": "飞书查询失败"}
        if not isinstance(product, dict):
            return None
        # 飞书附件的 extra 内嵌授权信息，仅展示文件名和大小。
        fields = {key: product[key] for key in (
            "记录id", "链接编号", "销售产品", "销售渠道", "销售店铺", "完整类目", "渠道类目", "品牌",
            "链接长标题", "产品短标题", "运费模版", "属性模版名称", "规格模版名称", "上架属性",
            "规格参数名", "规格模板_list", "上架状态", "商品ID",
        ) if key in product}
        for key in ("素材附件", "其他图片"):
            if isinstance(product.get(key), list):
                fields[key] = [{k: item.get(k) for k in ("name", "size")}
                               for item in product[key] if isinstance(item, dict)]
        return {"执行结果": "飞书查询成功", "查询结果": _output_fields(fields)}
    if job not in ("doudian_publish", DOUDIAN_REVIEW_JOB):
        return None
    report = result.get("report")
    report = report if isinstance(report, dict) else {}
    receipt = result.get("pending_review") or body.get("pending_review")
    receipt = receipt if isinstance(receipt, dict) else {}
    progress = result.get("review_retry") or receipt.get("progress")
    pid = report.get("商品ID") or receipt.get("product_id")
    state = report.get("商品核验")
    output = {}
    if isinstance(progress, dict) and (result.get("review_retry") or result.get("pending_review")):
        # 已提交但未得到最终结论时统一显示审核中，保留异常和空列表次数供排查。
        state = "审核中"
        output["查询进度"] = {k: progress[k] for k in ("attempt", "errors", "missing", "seen_pending") if k in progress}
    if state in ("详情可见", "审核通过"):
        label = "上架成功"
        if report.get("商品链接"):
            output["商品链接"] = report["商品链接"]
    elif state == "审核驳回":
        label = state
        output["审核原因"] = report.get("审核原因") or "请到抖店后台查看"
    elif state in ("审核中", "待核验"):
        label = "审核中"
    elif state == "核验失败":
        label = state
    else:
        return None
    if pid:
        output["商品ID"] = str(pid)
    if receipt:
        output["查询参数"] = {k: receipt[k] for k in ("product_id", "record_id", "shop") if k in receipt}
        product = receipt.get("product")
        output["查询参数"]["link_no"] = body.get("link_no") or (
            product.get("链接编号") if isinstance(product, dict) else None
        )
    return {"执行结果": label, **output}


def _validate_fanout(conn, job, body):
    # 只有管理员配置应用名。查询回包只能提供业务值，不能通过对象字段覆盖账号或调度参数。
    cfg = body["fanout"]
    if not isinstance(cfg, dict) or job in COLLECTION_JOBS or body.get("_downstream_config"):
        raise ValueError("拆分规则不能与内置采集或单下游配置混用")
    if not isinstance(cfg.get("field"), str) or not all(cfg["field"].split(".")):
        raise ValueError("fanout.field 请填写结果字段路径")
    if cfg.get("mode", "list") not in ("list", "pages"):
        raise ValueError("任务裂变方式无效")
    if cfg.get("mode") == "pages":
        start = cfg.get("start_page", 1)
        if type(start) is not int or start not in (1, 2) or cfg.get("key"):
            raise ValueError("按总页数裂变时从第 1 或第 2 页开始，以页码去重")
    if not isinstance(cfg.get("key", ""), str):
        raise ValueError("fanout.key 应为业务唯一字段路径")
    if not isinstance(cfg.get("after", []), list):
        raise ValueError("fanout.after 应为应用名数组")
    jobs = [cfg.get("job"), *cfg.get("after", [])]
    for target in jobs:
        if not isinstance(target, str) or target in PAGE_JOBS or target == job:
            raise ValueError("拆分目标应用无效")
        app = get_app_by_job(conn, target)
        if not app or not app["enabled"]:
            raise ValueError(f"拆分目标应用未启用：{target}")
    if len(set(jobs)) != len(jobs):
        raise ValueError("拆分和汇总应用不能重复")


def _unique_items(items, key):
    # 同一轮相同记录只生成一次。业务键相同而内容冲突时停止，避免任意覆盖一个版本。
    unique = {}
    for item in items:
        value = item
        if key:
            for part in key.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if type(value) not in (str, int) or not str(value).strip():
                raise ValueError("列表元素缺少有效业务唯一键")
        identity = str(value).strip() if key else json.dumps(item, sort_keys=True, ensure_ascii=False)
        if identity in unique and unique[identity] != item:
            raise ValueError("列表中同一个业务键出现不同内容，请核对来源")
        unique[identity] = item
    return list(unique.values())


def _spawn_steps(conn, row, body, latest, result, collector):
    # 首页与下游共用一个事务。cron 的 task_id 不变，关联时按本轮 run_id 找独立任务组。
    if collector:
        items = result.get("items", [])
        target = collector.get("page_job")
        after = [job for flag, job in collector["children"].items() if body.get(flag) is True]
        batch = result["batch_id"]
    else:
        _validate_fanout(conn, row["job"], body)
        cfg = body["fanout"]
        items = result
        for key in cfg["field"].split("."):
            items = items.get(key) if isinstance(items, dict) else None
        target, after = cfg["job"], cfg.get("after", [])
        batch = uuid.uuid4().hex
    # 总页数由入口查询返回。页码天然唯一，range 按需产生页号，避免预先复制整份列表。
    by_page = not collector and cfg.get("mode") == "pages"
    if by_page:
        if isinstance(items, str) and items.strip().isdecimal():
            items = int(items.strip())
        if type(items) is not int or items < 0:
            raise ValueError("总页数字段必须是非负整数，请核对结果路径")
        total_pages = items
        items = range(cfg.get("start_page", 1), total_pages + 1)
    elif not isinstance(items, list):
        raise ValueError("拆分结果必须是数组")
    elif collector:
        # 分页业务键为日期和页码，重复回报相同页只创建一次，冲突则整批拒绝。
        pages = {}
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get("day"), str)
                    or any(type(item.get(k)) is not int for k in ("number", "size", "total"))
                    or not 1 <= item["size"] <= 100 or item["number"] < 2
                    or (item["number"] - 1) * item["size"] >= item["total"]):
                raise ValueError("采集分页参数无效")
            key = (item["day"], item["number"])
            if pages.setdefault(key, item) != item:
                raise ValueError("同一天同一分页的参数冲突")
        items = list(pages.values())
    else:
        items = _unique_items(items, cfg.get("key"))
    if not items and body.get("skip_empty") is True and (not collector or not result.get("total")):
        after = []
    children = {}
    common = {"upstream_task_id": row["task_id"], "batch_id": batch, "item_count": len(items)}
    if items:
        app = get_app_by_job(conn, target)
        if not app or not app["enabled"]:
            raise ValueError("子任务应用未启用")
        for index, item in enumerate(items):
            # 统一通过 item 交付，索引从零开始，实际页码独立于索引。
            if by_page:
                item = {"page": item, "total_pages": total_pages}
            # 每个元素单独放入 item。只允许服务端附加拆分标记，避免任意列表内容控制执行流程。
            params = {**app["default_payload"], **common, "item": item, "item_index": index, "_split": True}
            if "fanout" in params or "_downstream_config" in params:
                raise ValueError("子任务默认参数不可嵌套拆分规则")
            # 每日利润采集的计划任务按「店铺 × 数据类型」扇出；店铺路由、账号和
            # 期望设备来自计划读取的受控配置，必须显式覆盖到子任务，普通 fanout
            # 仍保持继承父任务上下文的原语义。
            child_shop = row["shop_key"]
            child_account = row["account_name"]
            child_devices = [row["consumer"]] if collector else body.get("run_device_id", [])
            if target == "pdd_daily_unit":
                from . import catalog

                raw_shop = item.get("shop_key")
                if not isinstance(raw_shop, str) or not raw_shop.strip():
                    raise ValueError("pdd_daily_unit 的 item 缺少 shop_key")
                child_shop = raw_shop.strip()
                raw_account = item.get("account_name")
                if raw_account is not None and not isinstance(raw_account, str):
                    raise ValueError("pdd_daily_unit 的 account_name 必须是字符串")
                explicit_account = (raw_account or "").strip()
                shop = catalog.get_shop_by_key(conn, child_shop)
                # 显式账号优先；否则只在店铺恰有一个启用账号时自动选择，多账号
                # 不猜测，保留为空让 Worker 的登录解析暴露需配置的问题。
                child_account = explicit_account or _publish_account_name({}, shop)
                raw_device = item.get("device_id")
                if raw_device is not None:
                    if isinstance(raw_device, str):
                        device_list = [
                            part.strip()
                            for part in raw_device.replace("，", ",").replace("、", ",").split(",")
                            if part.strip()
                        ]
                    elif isinstance(raw_device, list) and all(isinstance(part, str) for part in raw_device):
                        device_list = [part.strip() for part in raw_device if part.strip()]
                    else:
                        raise ValueError("pdd_daily_unit 的 device_id 必须是字符串或字符串数组")
                    if device_list:
                        child_devices = device_list
            task = create_dispatch_task(
                conn, job=target, payload=params, priority=row["priority"], _derived=True,
                shop_key=child_shop, account_name=child_account,
                device_ids=child_devices,
                env_packages=app["env_packages"], expires_at=row["expires_at"])
            _link_workflow(conn, row, task["task_id"], latest)
            children[f"{target}#{index+1}"] = task["task_id"]
    for job in after:
        app = get_app_by_job(conn, job)
        if not app or not app["enabled"]:
            continue
        params = {**app["default_payload"], **common}
        if collector:
            params["dry_run"] = bool(body.get("dry_run") or params.get("dry_run"))
        if "fanout" in params or "_downstream_config" in params:
            raise ValueError("汇总应用不能嵌套拆分规则")
        if items:
            params["_waiting"] = True
        task = create_dispatch_task(conn, job=job, shop_key=row["shop_key"], priority=row["priority"],
                                    env_packages=app["env_packages"], payload=params, _derived=True)
        child = task["task_id"]
        _link_workflow(conn, row, child, latest)
        if items:
            conn.execute("UPDATE dispatch_tasks SET status=? WHERE task_id=?", (STATUS_WAIT_UPSTREAM, child))
        children[job] = child
    body["downstream_task_ids"] = children
    conn.execute("UPDATE dispatch_tasks SET payload_json=? WHERE task_id=?",
                 (json.dumps(body, ensure_ascii=False), row["task_id"]))


def _release_after(conn, tid, body, now):
    # ACK 写锁串行化最后两个回报。本次成功尚未写入，计入当前项，缺失或删除的子任务不能算成功。
    # 在数据库中计数，避免每完成一页都把所有对象的业务内容传回 Server。
    relation = """
        FROM workflow_members own
        JOIN workflow_members w ON w.workflow_id=own.workflow_id AND w.upstream_task_id=own.upstream_task_id
        JOIN dispatch_tasks task ON task.task_id=w.task_id WHERE own.task_id=? AND own.run_key=''
        AND json_extract(task.payload_json, '$.batch_id')=?
    """
    args = (tid, body["batch_id"])
    done = conn.execute("SELECT COUNT(*) AS n " + relation +
                        " AND json_extract(task.payload_json, '$._split') IS NOT NULL AND task.status=?",
                        (*args, STATUS_OK)).fetchone()["n"]
    if done + 1 != body["item_count"]:
        return
    for member in conn.execute("SELECT task.task_id,task.payload_json " + relation + " AND task.status=?",
                               (*args, STATUS_WAIT_UPSTREAM)).fetchall():
        params = json.loads(member["payload_json"])
        if params.pop("_waiting", False):
            conn.execute("UPDATE dispatch_tasks SET status=?,updated_at=?,payload_json=? WHERE task_id=? AND status=?",
                         (STATUS_QUEUED, now, json.dumps(params, ensure_ascii=False), member["task_id"], STATUS_WAIT_UPSTREAM))


def _release_workflow(conn, tid, now):
    """在成功回报的写事务中处理汇合，最多读取本组的 32 个节点。"""
    members = conn.execute("""
        SELECT t.task_id,t.status,t.payload_json FROM workflow_members parent
        JOIN workflow_members sibling ON sibling.workflow_id=parent.workflow_id
        JOIN dispatch_tasks t ON t.task_id=sibling.task_id
        WHERE parent.task_id=? AND parent.run_key=''
    """, (tid,)).fetchall()
    done = {r["task_id"] for r in members if r["status"] == STATUS_OK}
    for row in members:
        if row["status"] != STATUS_WAIT_UPSTREAM:
            continue
        payload = json.loads(row["payload_json"])
        parents = payload.get("_dag", {}).get("parents", [])
        # 只唤醒本次完成节点的直接后继。缺失、取消、失败和跳过均不能满足依赖。
        if tid in parents and done.issuperset(parents):
            payload.pop("_waiting", None)
            conn.execute("""UPDATE dispatch_tasks SET status=?,updated_at=?,payload_json=?
                            WHERE task_id=? AND status=?""",
                         (STATUS_QUEUED, now, json.dumps(payload, ensure_ascii=False),
                          row["task_id"], STATUS_WAIT_UPSTREAM))


def ack_dispatch_task(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    ok: bool,
    error: str = "",
    result: Any = None,
    leased_until: str | None = None,
    skipped: bool = False,
    run_id: str | None = None,
) -> dict[str, Any] | None:
    """确认完成；对终态幂等（重复 ack 不改 cron 下次时间）。

    仅当当前为「执行中」才推进状态；自行 commit/rollback。
    """
    tid = (task_id or "").strip()
    if not tid:
        return None
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT * FROM dispatch_tasks WHERE task_id = ?", (tid,)
        ).fetchone()
        if row is None:
            conn.commit()
            return None

        st = row["status"]
        # 已不在执行中：幂等返回当前快照（含 cron 已回到计划中）
        if st != STATUS_RUNNING:
            out = get_dispatch_by_id(conn, tid)
            conn.commit()
            return out

        finished = utc_now()
        now = format_iso(finished)
        finished_at = finished.timestamp()
        latest = conn.execute(
            f"SELECT id FROM dispatch_log_runs WHERE task_id=? ORDER BY {task_logs.LATEST_RUN_ORDER} LIMIT 1", (tid,),
        ).fetchone()
        if latest and (
            not run_id or latest["id"] != run_id
            or not row["leased_until"] or row["leased_until"] <= now
        ):
            # 只接受当前未到期批次的回报。续租会改变到期时刻，因此不比旧快照。
            conn.commit()
            return get_dispatch_by_id(conn, tid)
        if row["error"] == "restart_requested" and not ok:
            # Worker 先等待旧子进程退出再回报。若旧批次已经成功，继续正常成功路径，避免重复上架。
            if not latest or not run_id:
                conn.commit()
                return get_dispatch_by_id(conn, tid)
            if row["job"] in _PUBLISH_JOBS:
                # 子进程退出只能证明本地停止，平台可能已经收单。保留失败记录供人工核验，避免重放旧商品参数。
                reason = "上架中断，结果待核验。请核对平台商品和飞书商品 ID，确认未上架后再手动重试"
                conn.execute(
                    """UPDATE dispatch_tasks SET status=?, error=?, consumer='', leased_until=NULL,
                       updated_at=? WHERE task_id=?""", (STATUS_FAIL, reason, now, tid),
                )
                task_logs.finish_interrupted(conn, tid, reason)
                conn.commit()
                return get_dispatch_by_id(conn, tid)
            conn.execute(
                """UPDATE dispatch_tasks SET status=?, error='', consumer='', leased_until=NULL,
                   next_run_at=?, updated_at=?, payload_json=json_remove(payload_json, '$.downstream_task_id')
                   WHERE task_id=?""", (STATUS_QUEUED, now, now, tid),
            )
            task_logs.finish_interrupted(conn, tid, "已重启")
            expire_due_dispatch(conn)
            out = get_dispatch_by_id(conn, tid)
            conn.commit()
            return out
        if row["error"] == "cancel_requested":
            # 旧进程退出后才释放领取凭证，且取消的准备任务不能生成下游。
            conn.execute(
                """UPDATE dispatch_tasks SET status = ?, error = 'cancelled',
                   consumer = '', leased_until = NULL, updated_at = ? WHERE task_id = ?""",
                (STATUS_FAIL, now, tid),
            )
            task_logs.finish_interrupted(conn, tid, "已取消")
            out = get_dispatch_by_id(conn, tid)
            conn.commit()
            return out
        body = json.loads(row["payload_json"] or "{}")
        config = body.get("_downstream_config") if isinstance(body, dict) else None
        is_preparation = row["job"] == "feishu_prepare_product"
        collector = COLLECTORS.get(row["job"])
        if body.get("_dag") and skipped:
            ok, skipped, error = False, False, "步骤被跳过，未满足工作流依赖"
        if body.get("_dag") or config or is_preparation or collector or body.get("fanout") or body.get("_split"):
            # 同一 run_id 在续租后仍可创建下游；没有 run_id 的旧调用继续核对租约快照。
            same_run = bool(run_id) and latest and latest["id"] == run_id
            if not same_run and (
                not leased_until or leased_until != row["leased_until"] or leased_until <= now
            ):
                conn.commit()
                return get_dispatch_by_id(conn, tid)
            if row["expires_at"] and row["expires_at"] <= now:
                # 上游到期后不得创建下游或重试。普通发布的有效回报仍可记录平台结果。
                expire_due_dispatch(conn)
                out = get_dispatch_by_id(conn, tid)
                conn.commit()
                return out
        if body.get("_split"):
            if skipped:
                ok, skipped, error = False, False, "子任务跳过，不能视为采集成功"
            if ok and row["job"] in PAGE_JOBS:
                if not isinstance(result, dict) or any(result.get(k) != v for k, v in {
                    "batch_id": body["batch_id"], "shop_key": row["shop_key"],
                    "day": body["item"]["day"], "page": body["item"]["number"],
                }.items()):
                    ok, error = False, "分页回执与当前任务不匹配"
            if ok:
                _release_after(conn, tid, body, now)
            elif row["job"] in PAGE_JOBS and body.get("_retries", 0) < 3:
                body["_retries"] = body.get("_retries", 0) + 1
                return _reschedule_dispatch(conn, tid, body, latest, finished,
                                            finished + timedelta(seconds=10 * body["_retries"]), error)
        if (collector or body.get("fanout")) and ok and not skipped and not config:
            batch = result.get("batch_id") if isinstance(result, dict) else None
            if collector and (not isinstance(batch, str) or len(batch) != 32
                              or any(c not in "0123456789abcdef" for c in batch)
                              or result.get("shop_key") != row["shop_key"]):
                ok, error = False, "采集回执缺少有效批次或店铺不一致"
            else:
                # 子任务参数校验失败时回滚整组派生，但仍然记录本次入口失败，避免残留部分任务。
                conn.execute("SAVEPOINT split_tasks")
                try:
                    _spawn_steps(conn, row, body, latest, result, collector)
                except ValueError as exc:
                    conn.execute("ROLLBACK TO SAVEPOINT split_tasks")
                    ok, error = False, str(exc)
                finally:
                    conn.execute("RELEASE SAVEPOINT split_tasks")
        # 通过租约和批次校验后再写，和本轮回报同事务提交。重排前也要保存本次查询。
        if latest and not skipped and isinstance(result, dict):
            output = _business_output(row["job"], body, result, ok)
            if output:
                conn.execute(
                    "UPDATE dispatch_log_runs SET output_summary=?, output_json=? WHERE id=? AND task_id=?",
                    (output["执行结果"], json.dumps(output, ensure_ascii=False), latest["id"], tid),
                )
        if is_preparation and isinstance(result, dict):
            if not ok:
                error = result.get("error") or error
                if result.get("retryable") is True:
                    # 释放设备，使用既有定时队列做有上限的指数退避。
                    attempts = int(body.get("_prepare_attempts") or 0) + 1
                    body["_prepare_attempts"] = attempts
                    retry_at = finished + timedelta(seconds=min(300, 5 * 2 ** min(attempts - 1, 6)))
                    return _reschedule_dispatch(conn, tid, body, latest, finished, retry_at, error)
            elif not config:
                body["task_param"] = result.get("task_param")
                conn.execute("UPDATE dispatch_tasks SET payload_json = ? WHERE task_id = ?", (json.dumps(body, ensure_ascii=False), tid))
        if ok and not skipped and isinstance(result, dict):
            # 旧 Worker 在上架任务内已完成核验，直接成功也无需派生任何审核任务。
            if row["job"] == "doudian_publish" and not config and result.get("pending_review") is not None:
                try:
                    config = _review_downstream_config(row, body, result["pending_review"], finished)
                except ValueError as exc:
                    ok, error = False, str(exc)
            if row["job"] == DOUDIAN_REVIEW_JOB and result.get("review_retry") is not None:
                # 只接收审核进度，禁止回报改写设备、店铺或商品回执。轮次必须递增，避免异常 Worker 无限排队。
                retry = result["review_retry"]
                previous = body.get("review_retry") or {}
                attempt = retry.get("attempt") if isinstance(retry, dict) else None
                prior = previous.get("attempt", 0) if isinstance(previous, dict) else None
                # 即使平台一直没有返回在审记录，也只校验轮次连续性，不设审核时长上限。
                if type(attempt) is int and type(prior) is int and attempt == prior + 1 and attempt >= 1:
                    body["review_retry"] = {
                        key: retry[key] for key in ("attempt", "seen_pending", "missing", "errors", "pending_written")
                        if key in retry and isinstance(retry[key], int)
                    }
                    return _reschedule_dispatch(
                        conn, tid, body, latest, finished, finished + _REVIEW_INTERVAL,
                        message="网关：商品审核中，30 秒后再次查询",
                    )
                ok, error = False, "抖店审核查询轮次异常，请核对原商品"
        recurring = row["schedule_type"] == "cron" and bool((row["schedule_expr"] or "").strip())
        if config:
            # 周期任务可为每轮执行生成一条下游。当前租约校验和写事务保证重复回报不重复创建。
            if ok and not skipped and (recurring or not body.get("downstream_task_id")):
                mapping_error = "下游配置无效"
                try:
                    target = dict(config["task"])
                    if config.get("inherit_expires_at"):
                        target["expires_at"] = row["expires_at"]
                    app = get_app_by_job(conn, target["job"])
                    if not app or not app.get("enabled"):
                        mapping_error = "下游应用未启用或不存在"
                        raise ValueError(mapping_error)
                    result_key = config["result_key"]
                    mapping_error = "上游结果缺少配置的输出字段" if result_key else "上游未返回可用结果"
                    value = result.get(result_key) if result_key and isinstance(result, dict) else (
                        None if result_key else result
                    )
                    if value is None:
                        raise ValueError(mapping_error)
                    mapping_error = "下游参数或设备、店铺、过期配置无效"
                    target_payload = dict(target["payload"])
                    target_payload[config["target_key"]] = value
                    target_payload["upstream_task_id"] = tid
                    # 飞书准备 → 各平台上架：同步 record_id / 链接编号，去掉陈旧 task_params。
                    if (
                        is_preparation
                        and target["job"] in _PUBLISH_JOBS
                        and config["target_key"] == "task_param"
                    ):
                        target_payload["prepared_upstream_task_id"] = tid
                        target_payload.pop("task_params", None)
                        for key, field in (("record_id", "记录id"), ("link_no", "链接编号")):
                            if isinstance(value, dict) and value.get(field):
                                target_payload[key] = value[field]
                                source = target_payload.get("channel_task")
                                if isinstance(source, dict):
                                    target_payload["channel_task"] = {
                                        **source,
                                        key: value[field],
                                    }
                    # 正式链路不继承试跑/重上架开关；历史模板常误带 do_submit:false。
                    if target.get("job") == "doudian_publish":
                        target_payload.pop("do_submit", None)
                        target_payload.pop("force_republish", None)
                    downstream = create_dispatch_task(conn, **{**target, "payload": target_payload})
                    _link_workflow(conn, row, downstream["task_id"], latest)
                    body["downstream_task_id"] = downstream["task_id"]
                    conn.execute(
                        "UPDATE dispatch_tasks SET payload_json = ? WHERE task_id = ?",
                        (json.dumps(body, ensure_ascii=False), tid),
                    )
                except (ValueError, KeyError, TypeError):
                    ok, error = False, f"下游生成失败：{mapping_error}"
        # cron：仅从执行中推进一次
        if recurring:
            try:
                nxt = next_cron_after(row["schedule_expr"], utc_now())
                cur = conn.execute(
                    """
                    UPDATE dispatch_tasks
                    SET status = ?, error = ?, next_run_at = ?,
                        consumer = '', leased_until = NULL, updated_at = ?
                    WHERE task_id = ? AND status = ?
                    """,
                    (
                        STATUS_SCHEDULED,
                        "" if ok else (error or "fail"),
                        format_iso(nxt),
                        now,
                        tid,
                        STATUS_RUNNING,
                    ),
                )
                if int(cur.rowcount or 0) == 0:
                    out = get_dispatch_by_id(conn, tid)
                    conn.commit()
                    return out
                out = get_dispatch_by_id(conn, tid)
                if latest:
                    message = "网关：本次执行失败，已安排下次运行" if not ok else "网关：本次执行完成，已安排下次运行"
                    task_logs.finish(
                        conn, latest["id"], out, message=message,
                        status="成功" if ok else "失败", finished_at=finished_at,
                    )
                    out = get_dispatch_by_id(conn, tid)
                conn.commit()
                return out
            except ValueError:
                pass

        status = (STATUS_SKIPPED if skipped else STATUS_OK) if ok else STATUS_FAIL
        cur = conn.execute(
            """
            UPDATE dispatch_tasks
            SET status = ?, error = ?, consumer = '', leased_until = NULL,
                updated_at = ?
            WHERE task_id = ? AND status = ?
            """,
            (status, error or "", now, tid, STATUS_RUNNING),
        )
        if int(cur.rowcount or 0) == 0:
            out = get_dispatch_by_id(conn, tid)
            conn.commit()
            return out
        if status == STATUS_OK and body.get("_dag"):
            _release_workflow(conn, tid, now)
        out = get_dispatch_by_id(conn, tid)
        if latest:
            task_logs.finish(conn, latest["id"], out, finished_at=finished_at)
            out = get_dispatch_by_id(conn, tid)
        conn.commit()
        return out
    except Exception:
        conn.rollback()
        raise


def _filter_values(value: str | list[str] | None) -> list[str]:
    """旧调用传单个值，多选框用重复的查询参数，清空选择后不限制该列。"""
    values = [value] if isinstance(value, str) else value or []
    return list(dict.fromkeys(item.strip() for item in values if item.strip()))


# 先对命中的组号分页，再读取整组。周期入口展示该轮执行记录，避免把下一轮计划当成上轮状态。
_WORKFLOW_SOURCE = f"""
    SELECT d.*, w.workflow_id, w.workflow_name, w.upstream_task_id, w.run_key,
           COALESCE(w.workflow_id,d.task_id) AS group_key,
           COALESCE(history.status,d.status) AS step_status, history.device_id AS past_device,
           history.started_at AS past_start, history.finished_at AS past_end,
           history.output_summary AS past_summary
    FROM ({_DISPATCH_WITH_TIMING}) AS d
    LEFT JOIN workflow_members w ON w.task_id=d.task_id
    LEFT JOIN dispatch_log_runs history ON history.id=w.run_key AND history.task_id=d.task_id
"""


def _workflow_page(conn, where, args, limit, offset):
    source = f"({_WORKFLOW_SOURCE}) AS steps"
    # 默认实时刷新只按索引中的任务号和组号计数，不为全表逐条读取参数、路由和最近日志。
    index = source if where else """(
        SELECT t.id, COALESCE(w.workflow_id,t.task_id) AS group_key, r.started_at AS past_start
        FROM dispatch_tasks t LEFT JOIN workflow_members w ON w.task_id=t.task_id
        LEFT JOIN dispatch_log_runs r ON r.id=w.run_key
    ) AS steps"""
    keys = f"SELECT group_key, MAX(id) AS last_id, MAX(past_start) AS stamp FROM {index}{where} GROUP BY group_key"
    total = conn.execute(f"SELECT COUNT(*) AS total FROM ({keys}) AS hits", args).fetchone()["total"]
    page = conn.execute(f"{keys} ORDER BY last_id DESC, stamp DESC, group_key LIMIT ? OFFSET ?",
                        (*args, limit, offset)).fetchall()
    groups = {r["group_key"]: [] for r in page}
    if not groups:
        return [], total
    marks = ",".join("?" for _ in groups)
    for row in conn.execute(f"SELECT * FROM {source} WHERE group_key IN ({marks}) ORDER BY id", tuple(groups)):
        data = _row_to_dict(row)
        if data["run_key"]:
            data.update(status=data["step_status"], started_at=data["past_start"], finished_at=data["past_end"],
                        executed_device_id=data["past_device"], output_run_id=data["run_key"],
                        output_summary=data["past_summary"], next_run_at=None, duration_sec=None)
            if data["past_end"] is not None:
                # 计划参数会在下一轮被覆盖，历史行不展示当前轮次的下游和凭据。
                data.update(payload_json="{}", error="", consumer="", duration_sec=max(0, data["past_end"] - data["past_start"]))
        item = _dispatch_public(data)
        item.update(workflow_id=data["workflow_id"], workflow_name=data["workflow_name"],
                    upstream_task_id=data["upstream_task_id"], historical=bool(data["run_key"] and data["past_end"] is not None))
        groups[data["group_key"]].append(item)
    return [step for members in groups.values() for step in members], total


def list_dispatch_tasks(
    conn: sqlite3.Connection,
    *,
    grouped: bool = False,
    workflow: str | None = None,
    device_id: str | list[str] | None = None,
    status: str | list[str] | None = None,
    job: str | list[str] | None = None,
    q: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    args: list[Any] = []
    if workflow and workflow.strip():
        # 同一个输入框按名称或组号匹配。普通列表用 EXISTS 保持周期入口每条计划仅出现一次。
        match = "(INSTR(LOWER(workflow_name), LOWER(?)) > 0 OR INSTR(LOWER(workflow_id), LOWER(?)) > 0)"
        if grouped:
            clauses.append(match)
        else:
            clauses.append(f"EXISTS (SELECT 1 FROM workflow_members wf WHERE wf.task_id=task_rows.task_id AND {match})")
        args.extend([workflow.strip()] * 2)
    devices = _filter_values(device_id)
    if devices:
        # 设备可能是单个指定值、候选列表或实际领取设备。判断交集而不展开主表，避免重复计数。
        marks = ",".join("?" for _ in devices)
        if getattr(conn, "dialect", "") == "mysql":
            overlap = "JSON_OVERLAPS(route_ids_json, ?)"
            args.append(json.dumps(devices, ensure_ascii=False))
        else:
            overlap = f"EXISTS (SELECT 1 FROM json_each(route_ids_json) WHERE value IN ({marks}))"
            args.extend(devices)
        clauses.append(f"({overlap} OR device_id IN ({marks}) OR executed_device_id IN ({marks}))")
        args.extend(devices * 2)
    # 同列的选项用 IN 取并集，不同列通过下面的 AND 一起生效。
    state = ("CASE WHEN status = '执行中' AND error = 'cancel_requested' THEN '取消中' "
             "WHEN status = '执行中' AND error = 'restart_requested' THEN '重启中' ELSE status END")
    if grouped:
        state = state.replace("status", "step_status")
    for column, values in ((state, _filter_values(status)), ("job", _filter_values(job))):
        if values:
            marks = ",".join("?" for _ in values)
            clauses.append(f"({column}) IN ({marks})")
            args.extend(values)
    if q and q.strip():
        # 准备任务的记录 ID 在 source，下游可能在 task_param 或更深层。
        # SQLite 和 MySQL 都支持 INSTR，直接查完整参数，并将 % 和下划线视为普通字符。
        fields = ("task_id", "job", "device_id", "executed_device_id", "error", "payload_json")
        if grouped:
            fields += ("workflow_id", "workflow_name")
        clauses.append("(" + " OR ".join(
            f"INSTR(LOWER({field}), LOWER(?)) > 0" for field in fields
        ) + ")")
        args.extend([q.strip()] * len(fields))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    if grouped:
        where = where.replace("executed_device_id", "COALESCE(past_device,executed_device_id)")
        return _workflow_page(conn, where, args, limit, offset)
    # 只有按设备或关键词查找时，计数才需要关联最近一次执行记录。
    source = f"({_DISPATCH_WITH_TIMING}) AS task_rows" if devices or workflow or (q and q.strip()) else "dispatch_tasks"
    total = conn.execute(
        f"SELECT COUNT(*) AS total FROM {source}{where}", args
    ).fetchone()["total"]
    rows = conn.execute(
        f"SELECT * FROM ({_DISPATCH_WITH_TIMING}) AS task_rows{where} ORDER BY id DESC LIMIT ? OFFSET ?",
        (*args, int(limit), int(offset)),
    ).fetchall()
    return [x for x in (_dispatch_public(_row_to_dict(r)) for r in rows) if x], total


def requeue_dispatch_by_id(
    conn: sqlite3.Connection, task_id: str
) -> dict[str, Any] | None:
    """重启任务。已成功的上游只有在下游不存在时才能再次排队。"""
    previous = get_dispatch_by_id(conn, task_id)
    # 终态成功的节点可能已经触发多个下游，单步重跑会破坏同一轮的一致性。
    if previous and previous["payload"].get("_dag") and (
        previous["status"] == STATUS_OK or previous["error"] == "cancelled"
    ):
        return previous
    if previous and (previous["payload"].get("_waiting") or
                     (previous["status"] == STATUS_OK and (previous["payload"].get("_split")
                                                          or previous["payload"].get("downstream_task_ids")))):
        return previous
    if previous and previous["job"] in ("legacy_channel_copy", "doudian_prepare_feishu"):
        return previous
    now = _now()
    if previous and previous["status"] == STATUS_RUNNING:
        # 保留原 consumer 和租约占位，阻止本机和其他设备抢在旧进程退出前重新领取。
        child = previous["payload"].get("downstream_task_id")
        if not child or not get_dispatch_by_id(conn, child):
            conn.execute(
                """UPDATE dispatch_tasks SET error='restart_requested', updated_at=?
                   WHERE task_id=? AND status=? AND error != 'cancel_requested'""",
                (now, task_id, STATUS_RUNNING),
            )
        return get_dispatch_by_id(conn, task_id)
    target = "dispatch_tasks AS task"
    assignments = ""
    downstream_absent = """NOT EXISTS (
        SELECT 1 FROM dispatch_tasks AS downstream
        WHERE downstream.task_id = json_extract(task.payload_json, '$.downstream_task_id')
    )"""
    if getattr(conn, "dialect", "") == "mysql":
        # MySQL 不允许 UPDATE 直接从子查询读取目标表。自连接仍在同一条更新中核对下游。
        target += """ LEFT JOIN dispatch_tasks AS downstream
            ON downstream.task_id = json_extract(task.payload_json, '$.downstream_task_id')"""
        assignments = "task."
        downstream_absent = "downstream.task_id IS NULL"
    conn.execute(
        f"""
        UPDATE {target}
        SET {assignments}manual_run = 0, {assignments}status = ?, {assignments}error = '', {assignments}next_run_at = ?,
            {assignments}consumer = '', {assignments}leased_until = NULL, {assignments}updated_at = ?,
            {assignments}payload_json = json_remove(task.payload_json, '$.downstream_task_id')
        WHERE task.task_id = ? AND task.status IN (?, ?, ?, ?)
          AND task.error != 'cancel_requested'
          AND {downstream_absent}
          AND (
              task.job != 'doudian_prepare_feishu'
              OR task.status != '成功'
              OR json_type(task.payload_json, '$.downstream') = 'object'
          )
        """,
        (
            STATUS_QUEUED,
            now,
            now,
            task_id,
            STATUS_FAIL,
            STATUS_SCHEDULED,
            STATUS_PAUSED,
            STATUS_OK,
        ),
    )
    return get_dispatch_by_id(conn, task_id)


def run_now_dispatch(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    """立即执行：不等计划时间，立刻变为可领取的「排队中」。

    适用：计划中（含未来 next_run_at）、已暂停、排队中、失败、成功。
    不适用：执行中（已在跑，请用重启回收）。
    会把 next_run_at 置为当前时刻，清空 error/租约，供 scheduler 尽快 take。
    """
    current = get_dispatch_by_id(conn, task_id)
    if current and current["payload"].get("_dag") and current["error"] == "cancelled":
        return current
    # 手动执行仅让本次领取提前，仍须遵守账号、设备、并发和上下游约束。
    if not current or current["payload"].get("_waiting") or current["job"] in ("legacy_channel_copy", "doudian_prepare_feishu"):
        return current
    if current["status"] == STATUS_OK:
        current = requeue_dispatch_by_id(conn, task_id)
        if not current or current["status"] != STATUS_QUEUED:
            return current
    now = _now()
    cur = conn.execute(
        """
        UPDATE dispatch_tasks
        SET status = ?, error = '', next_run_at = ?, manual_run = 1,
            consumer = '', leased_until = NULL, updated_at = ?
        WHERE task_id = ? AND status IN (?, ?, ?, ?, ?)
          AND NOT (job = 'doudian_prepare_feishu' AND status = '成功')
          AND NOT (status = '成功' AND json_extract(payload_json, '$.downstream_task_id') IS NOT NULL)
        """,
        (
            STATUS_QUEUED,
            now,
            now,
            task_id,
            STATUS_SCHEDULED,
            STATUS_QUEUED,
            STATUS_PAUSED,
            STATUS_FAIL,
            STATUS_OK,
        ),
    )
    if int(cur.rowcount or 0) <= 0:
        return get_dispatch_by_id(conn, task_id)
    return get_dispatch_by_id(conn, task_id)


def pause_dispatch(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    """暂停：计划中 / 排队中 → 已暂停（不会被领取）。"""
    now = _now()
    conn.execute(
        """
        UPDATE dispatch_tasks
        SET status = ?, consumer = '', leased_until = NULL, updated_at = ?, manual_run = 0
        WHERE task_id = ? AND status IN (?, ?)
        """,
        (STATUS_PAUSED, now, task_id, STATUS_SCHEDULED, STATUS_QUEUED),
    )
    return get_dispatch_by_id(conn, task_id)


def delete_dispatch(conn: sqlite3.Connection, task_id: str) -> bool:
    # 整组删除会先移除成员关系。单删仍有关联的节点会使后继永久等待。
    member = conn.execute("""SELECT t.payload_json FROM dispatch_tasks t JOIN workflow_members w
                             ON t.task_id=w.task_id WHERE t.task_id=?""", (task_id,)).fetchone()
    if member and json.loads(member["payload_json"]).get("_dag"):
        return False
    cur = conn.execute(
        "DELETE FROM dispatch_tasks WHERE task_id = ? AND status != ?", (task_id, STATUS_RUNNING)
    )
    return int(cur.rowcount or 0) > 0


def cancel_dispatch(conn: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    """待执行任务直接取消，运行中的任务等 Worker 确认退出。"""
    previous = get_dispatch_by_id(conn, task_id)
    now = _now()
    if previous and previous["status"] in (STATUS_RUNNING, "取消中", "重启中"):
        conn.execute(
            "UPDATE dispatch_tasks SET error = 'cancel_requested', updated_at = ? WHERE task_id = ?",
            (now, task_id),
        )
        return get_dispatch_by_id(conn, task_id)
    changed = conn.execute(
        """
        UPDATE dispatch_tasks
        SET status = ?, error = 'cancelled', manual_run = 0,
            consumer = '', leased_until = NULL, updated_at = ?
        WHERE task_id = ? AND status IN (?, ?, ?, ?, ?, ?)
        """,
        (
            STATUS_FAIL,
            now,
            task_id,
            STATUS_WAIT_UPSTREAM,
            STATUS_PREP_RETRY,
            STATUS_SCHEDULED,
            STATUS_QUEUED,
            STATUS_RUNNING,
            STATUS_PAUSED,
        ),
    )
    if changed.rowcount and previous and previous["status"] == STATUS_RUNNING:
        # 手动结束当前领取，下一次领取将生成独立批次。
        task_logs.finish_interrupted(conn, task_id, "已取消")
    return get_dispatch_by_id(conn, task_id)


def batch_dispatch(
    conn: sqlite3.Connection,
    *,
    action: str,
    task_ids: list[str],
) -> dict[str, Any]:
    """批量：pause / resume / run_now / cancel / delete。"""
    act = (action or "").strip().lower()
    ids = [str(x).strip() for x in task_ids if str(x).strip()]
    if not ids:
        raise ValueError("task_ids 不能为空")
    ok_ids: list[str] = []
    fail_ids: list[str] = []
    for tid in ids:
        try:
            if act in ("pause", "暂停"):
                row = pause_dispatch(conn, tid)
                (ok_ids if row and row.get("status") == STATUS_PAUSED else fail_ids).append(
                    tid
                )
            elif act in ("resume", "restart", "requeue", "恢复", "重启"):
                row = requeue_dispatch_by_id(conn, tid)
                (ok_ids if row and row.get("status") in (STATUS_QUEUED, "重启中") else fail_ids).append(
                    tid
                )
            elif act in ("run_now", "run-now", "立即执行", "立即"):
                before = get_dispatch_by_id(conn, tid)
                row = run_now_dispatch(conn, tid)
                ok = (
                    before is not None
                    and before.get("status") != STATUS_RUNNING
                    and row is not None
                    and row.get("status") == STATUS_QUEUED
                )
                (ok_ids if ok else fail_ids).append(tid)
            elif act in ("cancel", "取消"):
                row = cancel_dispatch(conn, tid)
                (ok_ids if row and row.get("status") in (STATUS_FAIL, "取消中") else fail_ids).append(
                    tid
                )
            elif act in ("delete", "删除"):
                (ok_ids if delete_dispatch(conn, tid) else fail_ids).append(tid)
            else:
                raise ValueError(
                    "未知 action="
                    f"{action!r}；支持 pause/resume/run_now/cancel/delete"
                )
        except ValueError:
            raise
        except Exception:  # noqa: BLE001
            fail_ids.append(tid)

    return {
        "action": act,
        "ok_count": len(ok_ids),
        "fail_count": len(fail_ids),
        "ok_ids": ok_ids,
        "fail_ids": fail_ids,
    }

def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """两套队列按状态计数（真实 GROUP BY，固定顺序便于总览展示）。"""

    def _count(table: str, statuses: tuple[str, ...]) -> dict[str, int]:
        rows = conn.execute(
            f"SELECT status, COUNT(*) AS n FROM {table} GROUP BY status"
        ).fetchall()
        by_status = {str(r["status"]): int(r["n"]) for r in rows}
        # 先按约定状态排好，再附上库里出现的其它状态，避免漏计。
        out: dict[str, int] = {s: int(by_status.get(s) or 0) for s in statuses}
        for status, n in by_status.items():
            if status not in out:
                out[status] = n
        out["total"] = sum(by_status.values())
        return out

    return {
        "product": _count(
            "product_tasks",
            (
                STATUS_QUEUED,
                STATUS_RUNNING,
                STATUS_OK,
                STATUS_FAIL,
                STATUS_IMPORTED,
            ),
        ),
        "dispatch": _count(
            "dispatch_tasks",
            (
                STATUS_SCHEDULED,
                STATUS_WAIT_UPSTREAM,
                STATUS_PREP_RETRY,
                STATUS_QUEUED,
                STATUS_PAUSED,
                STATUS_RUNNING,
                STATUS_OK,
                STATUS_SKIPPED,
                STATUS_FAIL,
            ),
        ),
        "apps": int(
            conn.execute("SELECT COUNT(*) AS n FROM apps").fetchone()["n"]
        ),
    }


# ----- 应用（可调度脚本目录） -----


def _app_public(d: dict[str, Any] | None) -> dict[str, Any] | None:
    if not d:
        return None
    try:
        pkgs = json.loads(d.get("env_packages_json") or "[]")
    except json.JSONDecodeError:
        pkgs = []
    try:
        payload = json.loads(d.get("default_payload_json") or "{}")
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(pkgs, list):
        pkgs = []
    if not isinstance(payload, dict):
        payload = {}
    return {
        "id": d["id"],
        "job_name": d["job_name"],
        "display_name": d.get("display_name") or d["job_name"],
        "description": d.get("description") or "",
        "env_packages": pkgs,
        "default_payload": payload,
        "max_concurrency": int(d.get("max_concurrency") or 1),
        "enabled": bool(d.get("enabled", 1)),
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
    }


def list_apps(
    conn: sqlite3.Connection,
    *,
    enabled_only: bool = False,
) -> list[dict[str, Any]]:
    if enabled_only:
        rows = conn.execute(
            "SELECT * FROM apps WHERE enabled = 1 ORDER BY job_name ASC"
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM apps ORDER BY job_name ASC"
        ).fetchall()
    return [x for x in (_app_public(_row_to_dict(r)) for r in rows) if x]


def get_app_by_job(
    conn: sqlite3.Connection, job_name: str
) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM apps WHERE job_name = ?", ((job_name or "").strip(),)
    ).fetchone()
    return _app_public(_row_to_dict(row))


def create_app(
    conn: sqlite3.Connection,
    *,
    job_name: str,
    display_name: str = "",
    description: str = "",
    env_packages: list[str] | None = None,
    default_payload: dict[str, Any] | None = None,
    max_concurrency: int = 1,
    enabled: bool = True,
) -> dict[str, Any]:
    name = (job_name or "").strip()
    if not name:
        raise ValueError("job_name 不能为空")
    if get_app_by_job(conn, name):
        raise ValueError(f"应用已存在: {name}")
    now = _now()
    pkgs = [str(x).strip() for x in (env_packages or []) if str(x).strip()]
    title = (display_name or "").strip() or name
    conn.execute(
        """
        INSERT INTO apps(
            job_name, display_name, description,
            env_packages_json, default_payload_json, max_concurrency,
            enabled, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            name,
            title,
            (description or "").strip(),
            json.dumps(pkgs, ensure_ascii=False),
            json.dumps(default_payload or {}, ensure_ascii=False),
            max_concurrency,
            1 if enabled else 0,
            now,
            now,
        ),
    )
    return get_app_by_job(conn, name) or {"job_name": name}


def update_app(
    conn: sqlite3.Connection,
    job_name: str,
    *,
    display_name: str | None = None,
    description: str | None = None,
    env_packages: list[str] | None = None,
    default_payload: dict[str, Any] | None = None,
    max_concurrency: int | None = None,
    enabled: bool | None = None,
) -> dict[str, Any] | None:
    cur = get_app_by_job(conn, job_name)
    if not cur:
        return None
    now = _now()
    title = (
        (display_name.strip() if display_name is not None else cur["display_name"])
        or cur["job_name"]
    )
    desc = (
        description.strip()
        if description is not None
        else cur["description"]
    )
    pkgs = (
        [str(x).strip() for x in env_packages if str(x).strip()]
        if env_packages is not None
        else list(cur["env_packages"])
    )
    payload = (
        dict(default_payload)
        if default_payload is not None
        else dict(cur["default_payload"])
    )
    en = cur["enabled"] if enabled is None else bool(enabled)
    conn.execute(
        """
        UPDATE apps SET
            display_name = ?, description = ?,
            env_packages_json = ?, default_payload_json = ?, max_concurrency = ?,
            enabled = ?, updated_at = ?
        WHERE job_name = ?
        """,
        (
            title,
            desc,
            json.dumps(pkgs, ensure_ascii=False),
            json.dumps(payload, ensure_ascii=False),
            max_concurrency or cur["max_concurrency"],
            1 if en else 0,
            now,
            (job_name or "").strip(),
        ),
    )
    return get_app_by_job(conn, job_name)


def delete_app(conn: sqlite3.Connection, job_name: str) -> bool:
    cur = conn.execute(
        "DELETE FROM apps WHERE job_name = ?", ((job_name or "").strip(),)
    )
    return int(cur.rowcount or 0) > 0


def ensure_default_apps(conn: sqlite3.Connection) -> None:
    """若尚无应用，写入内置 doudian_publish（幂等）。"""
    n = int(conn.execute("SELECT COUNT(*) AS n FROM apps").fetchone()["n"])
    if n > 0:
        return
    create_app(
        conn,
        job_name="doudian_publish",
        display_name="抖店上架",
        description="抖店无影刀上架（apps.doudian_publish，mode=once）",
        env_packages=["doudian"],
        default_payload={
            "mode": "once",
            "task_params": {
                "链接编号": "DEMO",
                "销售渠道": "抖音",
                "销售店铺": "示例店铺",
                "shop": "示例店铺",
            },
        },
        enabled=True,
    )


def scrub_doudian_publish_run_flags(conn: sqlite3.Connection) -> None:
    """去掉应用默认里的 do_submit / force_republish。

    历史版本曾把 ``do_submit: false`` 写进 doudian_publish 默认 payload，
    管理端「新建任务」和下游模板会原样带上，导致正式上架被默认为试跑。
    运行开关若需要，由任务 payload 显式填写；缺省时业务侧默认正式提交。
    """
    app = get_app_by_job(conn, "doudian_publish")
    if not app:
        return
    payload = dict(app.get("default_payload") or {})
    changed = False
    for key in ("do_submit", "force_republish"):
        if key in payload:
            payload.pop(key, None)
            changed = True
    if not changed:
        return
    update_app(conn, job_name="doudian_publish", default_payload=payload)
