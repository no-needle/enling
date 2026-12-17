"""总览的整机物理内存监控。管理路由独立采样，SQLite 仅保存最近一天，
不占用任务库连接。接口只读内存中的快照，磁盘不可写时仍能展示本次运行的数据。
"""

# asyncio 把同步文件访问交给线程，并在路由停止时唤醒采样循环。
import asyncio
# contextlib 管理路由生命周期，并在 SQLite 事务完成后显式关闭连接。
from contextlib import asynccontextmanager, closing
# logging 只记录采集故障类型，不将本地路径发送给管理端。
import logging
# pathlib 读取 Linux 内核提供的物理内存计数。
from pathlib import Path
# sqlite3 用时间戳主键去重，复用 Compose 的持久数据卷。
import sqlite3
# sys 用于区分 Windows 开发机和生产 Linux。
import sys
# time.time 提供跨重启可比较的 Unix 秒。
import time

from ..db import resolve_db_path

_INTERVAL = 30
_DAY = 86400
_log = logging.getLogger("taskhub_server")


def _physical_memory():
    """返回总量和可用量，统一以字节传递，避免前端重复换算内核单位。"""
    if sys.platform == "win32":
        # ctypes 直接调用系统的 GlobalMemoryStatusEx。结构按 Windows ABI 排列，
        # 前两项是 DWORD，之后依次是物理、分页、虚拟内存及扩展可用量。
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
                ("remaining", ctypes.c_uint64 * 5),
            ]

        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise ctypes.WinError()
        return status.total, status.available

    # Docker 默认的 /proc/meminfo 展示 Linux 主机视角。MemAvailable 包含可回收
    # 缓存，直接减 MemFree 会把可回收缓存也算成业务占用。
    info = Path("/proc/meminfo").read_text(encoding="ascii")
    fields = {line.split()[0]: int(line.split()[1]) * 1024 for line in info.splitlines()
              if line.startswith(("MemTotal:", "MemAvailable:"))}
    return fields["MemTotal:"], fields["MemAvailable:"]


def _save(path, now, point):
    # 监控独立于调度库，即使使用 MySQL，仍可在已有数据卷上跨容器更新保留曲线。
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS samples (ts INTEGER PRIMARY KEY, used INTEGER, total INTEGER)")
        db.execute("DELETE FROM samples WHERE ts <= ? OR ts > ?", (now - _DAY, now))
        if point:
            db.execute("INSERT OR REPLACE INTO samples VALUES (?, ?, ?)", point)
        return db.execute("SELECT ts, used, total FROM samples ORDER BY ts").fetchall()


def _sample(path, previous):
    now = int(time.time())
    point = None
    try:
        total, available = _physical_memory()
        if total <= 0 or not 0 <= available <= total:
            raise ValueError("物理内存计数越界")
        point = (now, total - available, total)
    except (OSError, KeyError, ValueError, IndexError) as exc:
        _log.warning("无法读取主机内存（%s）", type(exc).__name__)

    try:
        rows = _save(path, now, point)
    except (OSError, sqlite3.Error) as exc:
        _log.warning("内存历史暂时仅保存在进程中（%s）", type(exc).__name__)
        rows = [row for row in previous if now - _DAY < row[0] < now]
        if point:
            rows.append(point)
    return rows, point


@asynccontextmanager
async def monitor(app):
    """首次采样完成再开放接口，之后每轮整体替换快照，避免读到半次更新。"""
    path = (app.state.db.path or resolve_db_path()).with_suffix(".memory.db")
    stop = asyncio.Event()
    app.state.memory = await asyncio.to_thread(_sample, path, [])

    async def collect():
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=_INTERVAL)
            except asyncio.TimeoutError:
                app.state.memory = await asyncio.to_thread(_sample, path, app.state.memory[0])

    task = asyncio.create_task(collect())
    try:
        yield
    finally:
        stop.set()
        await task


def snapshot(app):
    """以服务器时间为准过滤窗口。采样失败时保留历史，但不冒充实时读数。"""
    now = int(time.time())
    rows, point = app.state.memory
    return {
        "now": now, "interval": _INTERVAL,
        "current": point if point and 0 <= now - point[0] <= 2 * _INTERVAL else None,
        "samples": [row for row in rows if now - _DAY < row[0] <= now],
    }
