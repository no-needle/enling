"""设备任务日志暂存；应用线程只落盘，后台批量跨网络补传。"""

# logging 接入应用日志树，re 在日志出设备前过滤常见凭据字段。
import logging
import re
# sqlite3 保证暂存写入原子性；threading 隔离上报网络 I/O。
import sqlite3
from threading import Event, Thread
# time 为补传保留原始发生时间。
import time

from common.runlog import cleanup_expired_logs, log_root
from common.taskhub import TaskHubError

_RETENTION = 72 * 3600
_SECRET = re.compile(
    r'''(?im)(\b(?:authorization|cookie|set-cookie|[\w-]*token|password|sessionid)["']?\s*[:=]\s*)[^\r\n]+'''
)
_JWT = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+\b")


class TaskLogSpool:
    def __init__(self, hub):
        self.hub = hub
        self.path = log_root() / "dispatch-log-spool.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        cleanup_expired_logs(root=self.path.parent / "task_runs", max_age_hours=72)
        self.connection = sqlite3.connect(self.path)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute(
            "CREATE TABLE IF NOT EXISTS pending (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
            "run_id TEXT NOT NULL, created_at REAL NOT NULL, content TEXT NOT NULL)"
        )
        self.stop_event = Event()
        self.thread = Thread(target=self._upload_loop, name="dispatch-log-upload", daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
        self.thread.join()
        self.connection.close()

    def _upload_loop(self):
        # 专用连接避免日志采集线程等待网络请求，也保留进程重启后的待发记录。
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            next_cleanup = 0.0
            while True:
                try:
                    now = time.monotonic()
                    if now >= next_cleanup:
                        next_cleanup = now + 3600
                        with conn:
                            conn.execute("DELETE FROM pending WHERE created_at < ?", (time.time() - _RETENTION,))
                    if self._upload(conn) and not self.stop_event.is_set():
                        continue
                except (TaskHubError, OSError, ValueError, sqlite3.Error):
                    # 本地待发记录下次继续发送。不要在此记录日志，以免形成反馈循环。
                    pass
                if self.stop_event.is_set():
                    break
                self.stop_event.wait(3)
        finally:
            conn.close()

    def _upload(self, conn):
        rows = conn.execute("SELECT * FROM pending ORDER BY seq LIMIT 100").fetchall()
        if not rows:
            return False
        run_id = rows[0]["run_id"]
        entries = [dict(row) for row in rows if row["run_id"] == run_id]
        self.hub._call("POST", f"/dispatch/runs/{run_id}/logs", body={"entries": entries}, timeout=3)
        with conn:
            conn.executemany("DELETE FROM pending WHERE seq=?", [(entry["seq"],) for entry in entries])
        return len(rows) == 100


class TaskLogHandler(logging.Handler):
    # ensure_run_log 换应用日志文件时勿摘掉本 Handler，否则业务步骤进不了管理端运行日志。
    preserve_on_reset = True

    def __init__(self, spool, run_id):
        super().__init__()
        self.connection = sqlite3.connect(spool.path, check_same_thread=False)
        self.run_id = run_id
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))

    def emit(self, record):
        try:
            content = _JWT.sub("[已脱敏]", _SECRET.sub(r"\1[已脱敏]", self.format(record)))
            if self.connection is None:
                return
            with self.connection:
                self.connection.execute(
                    "INSERT INTO pending(run_id, created_at, content) VALUES (?, ?, ?)",
                    (self.run_id, record.created, content[:4096]),
                )
        except (sqlite3.Error, ValueError):
            # 日志写入故障不能阻断业务应用或任务回报。
            pass

    def close(self):
        # Handler 自身的锁串行化应用线程的 emit 与关闭。
        with self.lock:
            connection = self.connection
            if connection is not None:
                self.connection = None
                connection.close()
        super().close()
