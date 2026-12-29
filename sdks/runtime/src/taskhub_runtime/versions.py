"""从一次激活快照选择可用版本，校验安装标记和入口文件。"""

from .adapter import _signed

import sqlite3  # 用事务读取整组激活版本，进程意外退出时由数据库恢复。
from contextlib import closing  # Windows 上读完立即释放数据库文件。
import json  # 编码任务信封和结构化回执。
import os  # 区分 Windows 与 POSIX 的虚拟环境布局。
from pathlib import Path  # 将应用根目录固定到本机配置。
import re  # 校验本地目录名，防止任务标识穿越目录。



def app_home() -> Path:
    """可将安装目录放在源码之外，以便更新 Worker 时保留应用。"""
    return Path(os.getenv("TASKHUB_APP_HOME") or Path.home() / ".taskhub" / "apps").resolve()


def _python(release):
    return release / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _valid(job, version):
    return bool(re.fullmatch(r"[a-z][a-z0-9_]{0,79}", job)
                and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version))


def _selection(job=None):
    # 旧指针只作为未迁移应用的初始值，新记录始终优先。
    result = {}
    paths = [app_home() / job / "current"] if job else app_home().glob("*/current")
    for path in paths:
        if not path.is_file():
            continue
        try:
            result[path.parent.name] = path.read_text("ascii").strip()
        except (OSError, UnicodeError):
            result[path.parent.name] = ""
    db = app_home() / "activation.sqlite"
    if db.is_file():
        with closing(sqlite3.connect(db)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='active'").fetchone():
                query = "SELECT job, version FROM active"
                result.update(conn.execute(query + " WHERE job=?", (job,)) if job else conn.execute(query))
    return result


def active_release(job):
    if _signed(job) or not _valid(job, "0.0.0"):
        return None
    return _release(job, _selection(job))


def _release(job, selection):
    """指针缺失表示尚未迁移。已安装但损坏时禁止静默降级到源码。"""
    # 已存在的本地 ZIP 指针也不能覆盖分发库管理的签名插件。
    if _signed(job) or not _valid(job, "0.0.0"):
        return None
    if job not in selection:
        return None
    version = selection[job]
    release = app_home() / job / version
    if not _valid(job, version) or not _python(release).is_file() or not (release / "ready").is_file():
        raise RuntimeError(f"应用版本不可用 {job}")
    try:
        config = json.loads((release / "app.json").read_text(encoding="utf-8"))
        if (config["app_id"] != job or config["version"] != version or config["protocol_version"] != 1):
            raise ValueError("版本信息不匹配")
        module, symbol = config["entrypoint"].split(":")
        source = release.joinpath(*module.split("."))
        if not symbol.isidentifier() or not (source.with_suffix(".py").is_file() or (source / "__init__.py").is_file()):
            raise ValueError("缺少入口模块")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise RuntimeError(f"应用清单损坏 {job}") from exc
    return release


def installed_versions():
    return _versions(_selection())


def _versions(selection):
    """单个损坏的安装不应中断整台设备的心跳。"""
    versions = {}
    for job in selection:
        try:
            release = _release(job, selection)
            if release:
                versions[job] = release.name
        except (RuntimeError, OSError, UnicodeError):
            continue
    return versions


def available_jobs(source_jobs):
    """安装指针优先。损坏版本不能因存在同名源码而被心跳再次声明为可用。"""
    selection = _selection()
    versions = _versions(selection)
    legacy = set() if os.getenv("TASKHUB_INSTALLED_ONLY") == "1" else set(source_jobs)
    legacy.difference_update(selection)
    # 注册表仅将已通过设备校验的插件放入该保留命名空间。
    legacy.update(job for job in source_jobs if _signed(job))
    return sorted(legacy | versions.keys()), versions
