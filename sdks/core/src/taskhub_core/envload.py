"""应用配置由运行入口选定，SDK 只消费当前应用已加载的环境。

源码工程只读自身 .env，安装版只读设备上当前应用或其绑定的客户配置。
旧平台加载接口仅返回已选文件，避免重复加载或通过任务参数切换应用。
"""

from __future__ import annotations

import os  # 读取独立进程的设备根目录，版本切换时仍复用同一份配置和回执。

# Path：定位仓库根与各包 .env。
from pathlib import Path

# typing：返回已加载路径列表。
from typing import Iterable

# python-dotenv：把 .env 写入 os.environ。
from dotenv import dotenv_values
import re  # 只允许本地清单声明的普通配置名，避免目录穿越。
from contextlib import contextmanager  # 调试结束时恢复调用方的环境。

# 源码按 SDK 分目录，发行包则按安装路径平铺。两者的配置根目录必须分别解析。
_REPO_ROOT = Path(__file__).resolve().parents[1]
if _REPO_ROOT.parts[-3:] == ("sdks", "core", "src"):
    _REPO_ROOT = _REPO_ROOT.parents[2]
# 运行库安装在虚拟环境时，开发者从独立应用目录启动，不能把配置和状态写进 site-packages。
if _REPO_ROOT.name in {"site-packages", "dist-packages"}:
    _REPO_ROOT = Path.cwd()


def repo_root() -> Path:
    """返回仓库根目录（含 ``AGENTS.md`` / 顶层业务包的那一层）。"""
    # Worker 在导入应用前指定路径。普通源码运行仍按仓库所在位置定位。
    override = os.getenv("TASKHUB_RUNTIME_ROOT")
    return Path(override).resolve() if override else _REPO_ROOT


# 仅旧版设备需要按平台识别根目录会话。新应用在清单中显式声明 config/ 和 runtime/ 路径。
_PLATFORM_NAMES = frozenset({"doudian", "pdd", "tmall", "kwaixiaodian", "bianjie"})


def platform_state_dir(platform: str) -> Path:
    """新设备统一使用 runtime。旧设备有会话时沿用原位置，避免丢失账号绑定。"""
    if platform not in _PLATFORM_NAMES:
        raise ValueError("未知平台")
    root = repo_root()
    current, old = root / "runtime" / platform, root / platform
    if not current.exists() and old.is_dir() and (
        any(old.glob("*_session.json")) or (old / ".pdd_sessions").is_dir()
        or (old / ".bianjie_devices.json").is_file()
    ):
        return old
    return current


def _manifest_path(root: Path, relative: str) -> Path:
    """调试和安装执行共用清单路径。新平台可直接声明 runtime/<平台>/...，无需加入旧平台名单。"""
    parts = Path(relative).parts
    target = root / relative
    if len(parts) > 1 and parts[0] in _PLATFORM_NAMES:
        target = platform_state_dir(parts[0]).joinpath(*parts[1:])
    target.resolve().relative_to(root.resolve())
    return target


def load_envs(
    *package_dirs: str | Path,
    override_package: bool = True,
) -> list[Path]:
    """兼容历史签名。SDK 不搜索目录，任何参数都不能改变启动时选定的配置。"""
    return list(_LOADED)


def load_envs_for_job(job_packages: Iterable[str] | None = None) -> list[Path]:
    """仅返回当前应用已加载的配置，忽略任务指定的目录。"""
    # 单个目录字符串作为整体传递，避免被拆成逐字符的目录名。
    return load_envs(job_packages) if isinstance(job_packages, str) else load_envs(*(job_packages or ()))

# 仅在应用专用进程设置，常驻 Worker 的环境不参与业务配置合并。
_APPLICATION = None
_ACTIVE_JOB = None
_LOADED = ()
_SYSTEM_KEYS = frozenset("SYSTEMROOT WINDIR COMSPEC PATH PATHEXT TEMP TMP TMPDIR USERNAME USERPROFILE HOME LOCALAPPDATA APPDATA PROGRAMFILES PROGRAMFILES(X86) PROGRAMDATA LANG LC_ALL TZ".split())


def _system_env():
    """保留操作系统启动 Python 和浏览器所需的路径，不继承凭据或 Python 搜索路径。"""
    return {key: value for key, value in os.environ.items() if key.upper() in _SYSTEM_KEYS}


def _app_dir(root, job, *, installed):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", job):
        raise ValueError("非法应用标识")
    base = root.resolve() / ("runtime/applications" if installed else "applications") / job
    if base.resolve() != base:
        raise ValueError("应用配置目录不能重定向")
    return base


def _bound_base(base, version):
    """设备按应用和版本选择本机配置。绑定只允许引用本应用 profiles 下的名称。"""
    if not re.fullmatch(r"[0-9]+[.][0-9]+[.][0-9]+", version):
        raise ValueError("应用版本格式无效")
    pointer = base / "bindings" / version
    if pointer.resolve() != pointer:
        raise ValueError("配置绑定不得重定向")
    profile = pointer.read_text("utf8") if pointer.exists() else ""
    if not profile:
        return base
    target = base / "profiles" / profile
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", profile) or target.resolve() != target or not target.is_dir():
        raise ValueError("未找到应用专属配置")
    return target


def _app_values(base, config):
    """只接受应用自身文件，关闭 dotenv 插值，避免从父进程间接引用其他凭据。"""
    file = base / ".env"
    if file.resolve() != file or file.is_symlink():
        raise ValueError("应用配置文件不能重定向")
    if not file.is_file():
        return {}, []
    values = {}
    # 禁用插值，防止通过变量引用间接读取宿主令牌。系统启动参数也不能由应用覆盖。
    for key, value in dotenv_values(file, interpolate=False, encoding="utf-8-sig").items():
        if value is None:
            continue
        if key.upper() in _SYSTEM_KEYS | {"TASKHUB_RUNTIME_ROOT", "TASKHUB_APP_HOME", "TASKHUB_INSTALLED_ONLY"} or key.upper().startswith("PYTHON"):
            raise ValueError("业务配置不得改变系统启动路径")
        values[key] = value
    return values, [file]


@contextmanager
def _application_scope(base, config, runtime):
    """仅在专用进程进入。调试异常同样恢复环境，任务参数不参与目录选择。"""
    global _APPLICATION, _LOADED, _ACTIVE_JOB
    values, files = _app_values(base, config)
    previous, prior, loaded = dict(os.environ), _APPLICATION, _LOADED
    prior_job = _ACTIVE_JOB
    system = _system_env()
    try:
        _ACTIVE_JOB = config["app_id"]
        _APPLICATION, _LOADED = base, files
        os.environ.clear()
        os.environ.update(system)
        os.environ.update(values)
        os.environ["TASKHUB_RUNTIME_ROOT"] = str(runtime)
        for key, relative in config.get("default_paths", {}).items():
            os.environ.setdefault(key, str(_manifest_path(runtime, relative)))
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)
        _ACTIVE_JOB = prior_job
        _APPLICATION, _LOADED = prior, loaded
