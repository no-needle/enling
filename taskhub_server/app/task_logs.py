"""保存跨设备任务日志；SQLite 唯一键让断线补传保持幂等。"""

# time 提供 Unix 时间用于 72 小时保留窗口，避免设备时区影响。
import time

from common.runlog import cleanup_expired_logs, log_root

RETENTION_SECONDS = 72 * 3600


def start(conn, task_id, run_id, device_id):
    now = time.time()
    # 由领取事务统一提交，避免任务已被占用却没有对应日志批次。
    conn.execute(
        "INSERT INTO dispatch_log_runs(id, task_id, started_at, device_id, status) "
        "VALUES (?, ?, ?, ?, '执行中')", (run_id, task_id, now, device_id),
    )
    conn.execute(
        "INSERT INTO dispatch_log_entries(run_id, seq, created_at, content) VALUES (?, -1, ?, ?)",
        (run_id, now, f"网关：设备 {device_id} 已领取任务"),
    )


def append(conn, run_id, entries):
    now = time.time()
    with conn:
        if not conn.execute("SELECT 1 FROM dispatch_log_runs WHERE id=?", (run_id,)).fetchone():
            return
        # 上限取服务器收件时间，防止客户端时钟超前延长保留期。
        conn.executemany(
            "INSERT OR IGNORE INTO dispatch_log_entries(run_id, seq, created_at, content) "
            "VALUES (?, ?, ?, ?)",
            [(run_id, e.seq, min(now, e.created_at), e.content) for e in entries
             if e.created_at >= now - RETENTION_SECONDS],
        )


def finish(conn, run_id, row, *, message=None, status=None):
    now = time.time()
    conn.execute(
        "UPDATE dispatch_log_runs SET status=?, finished_at=? "
        "WHERE id=? AND task_id=? AND finished_at IS NULL",
        (status or row["status"], now, run_id, row["task_id"]),
    )
    message = message or f"网关：任务{row['status']}"
    if row.get("error"):
        message += f"。{row['error']}"
    child = (row.get("payload") or {}).get("downstream_task_id")
    if child:
        message += f"。下游任务 {child}"
    conn.execute(
        "INSERT OR IGNORE INTO dispatch_log_entries(run_id, seq, created_at, content) "
        "SELECT id, 0, ?, ? FROM dispatch_log_runs WHERE id=? AND task_id=?",
        (now, message[:4096], run_id, row["task_id"]),
    )


def finish_interrupted(conn, task_id, status):
    run = conn.execute(
        "SELECT id FROM dispatch_log_runs WHERE task_id=? AND finished_at IS NULL "
        "ORDER BY started_at DESC LIMIT 1", (task_id,),
    ).fetchone()
    if run:
        finish(conn, run["id"], {"task_id": task_id, "status": status})


def mark_timeouts(conn, status, now):
    # 与租约回收放在同一事务，超时只写入该任务最近一次领取的批次。
    expired = """
        SELECT (SELECT id FROM dispatch_log_runs WHERE task_id=t.task_id
                ORDER BY started_at DESC LIMIT 1)
        FROM dispatch_tasks t WHERE t.status=? AND t.leased_until<?
    """
    conn.execute(
        f"UPDATE dispatch_log_runs SET status='超时', finished_at=? "
        f"WHERE finished_at IS NULL AND id IN ({expired})", (time.time(), status, now),
    )
    conn.execute(
        "INSERT OR IGNORE INTO dispatch_log_entries(run_id, seq, created_at, content) "
        "SELECT (SELECT id FROM dispatch_log_runs WHERE task_id=t.task_id "
        "ORDER BY started_at DESC LIMIT 1), 0, ?, '网关：执行租约超时，任务已重新入队' "
        "FROM dispatch_tasks t WHERE t.status=? AND t.leased_until<?",
        (time.time(), status, now),
    )


def cleanup_local():
    cleanup_expired_logs(root=log_root() / "task_runs", max_age_hours=72)


def list_runs(conn, task_id, limit, offset):
    cutoff = time.time() - RETENTION_SECONDS
    total = conn.execute("SELECT COUNT(*) FROM dispatch_log_runs WHERE task_id=?", (task_id,)).fetchone()[0]
    rows = conn.execute(
        # 未完成的批次没有实际耗时。MAX 避免系统时钟校正造成负值。
        "SELECT id, started_at, finished_at, status, device_id, "
        "MAX(0, finished_at - started_at) AS duration_sec, "
        "EXISTS (SELECT 1 FROM dispatch_log_entries WHERE run_id=r.id AND created_at>=?) AS has_logs "
        "FROM dispatch_log_runs r WHERE task_id=? ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
        (cutoff, task_id, limit, offset),
    )
    return {"items": [dict(row) for row in rows], "total": total}


def read(conn, task_id, run_id, after, before):
    cutoff = time.time() - RETENTION_SECONDS
    run = conn.execute(
        "SELECT id, started_at FROM dispatch_log_runs WHERE task_id=? AND (? IS NULL OR id=?) "
        "ORDER BY started_at DESC, id DESC LIMIT 1", (task_id, run_id, run_id),
    ).fetchone()
    if run is None:
        return {"runs": [], "run_id": None, "cursor": 0, "content": "", "available": False}
    run_id = run["id"]
    runs = [dict(run)]
    # 初次读取最近 500 条；后续按服务端流水号读取，补传乱序也不会漏行。
    order = "ASC" if after else "DESC"
    rows = list(conn.execute(
        f"SELECT id, content FROM dispatch_log_entries WHERE run_id=? AND id>? "
        f"AND created_at>=? AND (? IS NULL OR id<?) ORDER BY id {order} LIMIT 501",
        (run_id, after, cutoff, before, before),
    ))
    more = len(rows) > 500
    rows = rows[:500]
    if not after:
        rows.reverse()
    return {"runs": runs, "run_id": run_id, "cursor": rows[-1]["id"] if rows else after,
            "first": rows[0]["id"] if rows else None,
            "content": "\n".join(row["content"] for row in rows), "available": bool(rows),
            "truncated": more and not after, "has_more": more and bool(after)}


def cleanup(conn):
    cutoff = time.time() - RETENTION_SECONDS
    with conn:
        conn.execute("DELETE FROM dispatch_log_entries WHERE created_at < ?", (cutoff,))
