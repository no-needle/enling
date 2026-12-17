"""总览分开记录宿主机与 Server 容器的 24 小时内存曲线。

Windows Docker Desktop 通过只读目录提供整机采样，容器从自身的 cgroup 读数。
读取、落盘都在后台线程完成，管理接口只读最近一次完整快照。
"""

# asyncio 在线程中执行文件操作，服务停止时唤醒采集循环。
import asyncio
# contextlib 为 FastAPI 路由提供生命周期管理，并显式关闭 SQLite 连接。
from contextlib import asynccontextmanager, closing
# json 解析本机只读目录中的 Windows 快照。
import json
# logging 只记录采集故障类型，不向页面泄漏路径。
import logging
# pathlib 定位 Linux 的容器标记和内存计数文件。
from pathlib import Path
# platform 根据内核标识区分 Docker Desktop 虚拟机和普通 Linux。
import platform
# sqlite3 用序列名和时间戳去重，不占用调度库连接。
import sqlite3
# sys 区分原生 Windows 和 Linux。
import sys
# time 使用 Unix 秒校验宿主机时间和清理过期记录。
import time

from ...host_memory import _physical_memory
from ..db import resolve_db_path

_INTERVAL = 30
_DAY = 86400
_HOST_FILE = Path("/run/taskhub-host/memory.json")
_CGROUP = Path("/sys/fs/cgroup")
_CONTAINER = sys.platform == "linux" and any(
    path.exists() for path in (Path("/.dockerenv"), Path("/run/.containerenv"), _HOST_FILE.parent)
)
# WSL2 的 MemTotal 可能只有 Windows 物理内存的一半。即使采集器未启动，也不能当作整机展示。
_VIRTUAL_HOST = sys.platform == "linux" and any(
    marker in platform.release().lower() for marker in ("microsoft", "wsl", "linuxkit", "docker-desktop")
)
_log = logging.getLogger("taskhub_server")


def _windows_point(now):
    # 只接受小型数字快照。保留采集器的时间戳，防止读取旧文件时把离线伪装成实时。
    try:
        with _HOST_FILE.open("rb") as stream:
            raw = stream.read(1025)
        if len(raw) > 1024:
            return None
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("source") != "windows":
            return None
        ts, used, total = data["ts"], data["used"], data["total"]
        if not all(type(n) is int for n in (ts, used, total)):
            return None
        if 0 <= now - ts <= 2 * _INTERVAL and 0 <= used <= total and 0 < total < 2**63:
            return ts, used, total
    except (OSError, KeyError, ValueError):
        # 文件不存在、短暂不可读或内容损坏只影响整机，容器采样仍然继续。
        pass
    return None


def _container_point(now, kernel_total):
    # 与 Docker CLI 的 stats 保持一致，v2 扣除 inactive_file，v1 使用层级总和。
    # 参考 https://docs.docker.com/reference/cli/docker/container/stats/
    if (_CGROUP / "memory.current").is_file():
        directory = _CGROUP
        usage_file, limit_file, cache_key = "memory.current", "memory.max", "inactive_file"
    else:
        directory = _CGROUP / "memory"
        usage_file, limit_file, cache_key = "memory.usage_in_bytes", "memory.limit_in_bytes", "total_inactive_file"
    usage = int((directory / usage_file).read_text(encoding="ascii"))
    maximum = (directory / limit_file).read_text(encoding="ascii").strip()
    stats = (directory / "memory.stat").read_text(encoding="ascii").splitlines()
    inactive = int(dict(line.split() for line in stats)[cache_key])
    # v2 的 max 和 v1 的极大整数都代表未单独限额，此时分母是 Docker 环境可见内存。
    limit = int(maximum) if maximum != "max" else kernel_total
    capacity = min(limit, kernel_total)
    used = usage - inactive if 0 < inactive < usage else usage
    if capacity <= 0 or not 0 <= used <= capacity:
        raise ValueError("容器内存计数越界")
    return (now, used, capacity), limit < kernel_total


def _save(path, now, points):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=1)) as db, db:
        # 旧 samples 无来源，可能混入 WSL 数据。仅按原保留期清理，不读入任何新曲线。
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='samples'").fetchone():
            db.execute("DELETE FROM samples WHERE ts <= ? OR ts > ?", (now - _DAY, now))
        db.execute("""CREATE TABLE IF NOT EXISTS memory_series (
            source TEXT, ts INTEGER, used INTEGER, total INTEGER, PRIMARY KEY(source, ts)
        )""")
        db.execute("DELETE FROM memory_series WHERE ts <= ? OR ts > ?", (now - _DAY, now))
        db.executemany("INSERT OR REPLACE INTO memory_series VALUES (?, ?, ?, ?)",
                       [(name, *point) for name, point in points.items() if point])
        return {name: db.execute(
            "SELECT ts, used, total FROM memory_series WHERE source=? ORDER BY ts", (name,)
        ).fetchall() for name in points}


def _sample(path, previous, now):
    # 即使快照文件缺失，已知的虚拟机环境也只接受来自宿主机的实际物理内存。
    external = _VIRTUAL_HOST or (_CONTAINER and _HOST_FILE.is_file())
    source = "windows" if external or sys.platform == "win32" else "linux"
    host = _windows_point(now) if external else None
    container, limited = None, False
    try:
        total, available = _physical_memory()
        if total <= 0 or not 0 <= available <= total:
            raise ValueError("物理内存计数越界")
        if not external:
            host = (now, total - available, total)
        if _CONTAINER:
            container, limited = _container_point(now, total)
    except (OSError, KeyError, ValueError, IndexError) as exc:
        _log.warning("无法读取本机内存计数（%s）", type(exc).__name__)

    points = {source: host}
    if _CONTAINER:
        points["container"] = container
    try:
        rows = _save(path, now, points)
    except (OSError, sqlite3.Error) as exc:
        _log.warning("内存历史暂时仅保存在进程中（%s）", type(exc).__name__)
        rows = {}
        previous = previous or {}
        for name, point in points.items():
            history = previous.get("container") if name == "container" else previous
            # 反复读到同一份 Windows 文件不会产生新点，时钟回拨时也保持曲线按时间递增。
            upper = point[0] if point else now + 1
            rows[name] = [p for p in (history or {}).get("samples", []) if now - _DAY < p[0] < upper]
            if point:
                rows[name].append(point)
    return {
        "source": source if host else "host_unavailable",
        "current": host, "samples": rows[source],
        "container": {"current": container, "samples": rows["container"], "limited": limited}
        if _CONTAINER else None,
    }


@asynccontextmanager
async def monitor(app):
    """每轮整体替换快照，避免整机和容器显示不同轮的统计。"""
    path = (app.state.db.path or resolve_db_path()).with_suffix(".memory.db")
    stop = asyncio.Event()
    app.state.memory = await asyncio.to_thread(_sample, path, None, int(time.time()))

    async def collect():
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=_INTERVAL)
            except asyncio.TimeoutError:
                app.state.memory = await asyncio.to_thread(_sample, path, app.state.memory, int(time.time()))

    task = asyncio.create_task(collect())
    try:
        yield
    finally:
        stop.set()
        await task


def snapshot(app):
    """保留原有整机字段，附加容器曲线。任一来源采样中断时只隐藏该来源的实时值。"""
    now = int(time.time())
    state = app.state.memory

    def recent(series):
        point = series["current"]
        return {
            "current": point if point and 0 <= now - point[0] <= 2 * _INTERVAL else None,
            "samples": [row for row in series["samples"] if now - _DAY < row[0] <= now],
        }

    host = recent(state)
    container = state["container"]
    return {
        "now": now, "interval": _INTERVAL,
        **host, "source": state["source"] if host["current"] else "host_unavailable",
        "container": {**recent(container), "limited": container["limited"]} if container else None,
    }
