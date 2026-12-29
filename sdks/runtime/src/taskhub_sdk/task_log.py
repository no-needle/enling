"""让源码任务与独立应用共用脱敏规则和本地回执库，应用无需导入调度器。"""

import logging  # 接入运行日志树，避免把普通输出误作任务回执。
import re  # 屏蔽常见凭据和令牌。
import sqlite3  # 将业务日志按运行编号原子写入设备暂存库。

_SECRET = re.compile(
    r'''(?im)(\b(?:authorization|cookie|set-cookie|[\w-]*token|password|sessionid)["']?\s*[:=]\s*)[^\r\n]+'''
)
_JWT = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+\b")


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
