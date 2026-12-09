"""将 TaskHub 后台和 Uvicorn 错误写入管理页可读的轮转日志。"""

# contextlib：服务退出时移除文件处理器。
from contextlib import contextmanager

# logging：复用已有日志记录，轮转限制单个文件大小。
import logging
from logging.handlers import RotatingFileHandler

# os：用进程号区分多个 Server 进程的日志文件。
import os

# re：隐藏 WebSocket URL 中的令牌。
import re

from common.runlog import log_root


def _redact_log_text(text):
    return re.sub(r"(?i)([?&]token=)[^&\s\"'<>]+", r"\1[已脱敏]", text)


def _redact_record(record):
    message = record.getMessage()
    redacted = _redact_log_text(message)
    if redacted != message:
        record.msg, record.args = redacted, ()
    return True


@contextmanager
def capture_server_log():
    directory = log_root() / "taskhub_server"
    handler = None
    server = logging.getLogger("taskhub_server")
    # Uvicorn 访问日志可能包含 WebSocket 查询参数，只采集启动和错误日志。
    uvicorn = logging.getLogger("uvicorn.error")
    previous_level = server.level
    uvicorn.addFilter(_redact_record)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            directory / f"server_{os.getpid()}.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        # 保留 .log 扩展名，轮转文件也能从现有管理接口查看。
        handler.namer = lambda name: ".".join(name.rsplit(".log.", 1)) + ".log"
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        server.setLevel(logging.INFO)
        server.addHandler(handler)
        uvicorn.addHandler(handler)
    except OSError:
        server.exception("无法打开 Server 后台日志文件")
    try:
        yield
    finally:
        uvicorn.removeFilter(_redact_record)
        if handler:
            server.removeHandler(handler)
            uvicorn.removeHandler(handler)
            server.setLevel(previous_level)
            handler.close()
