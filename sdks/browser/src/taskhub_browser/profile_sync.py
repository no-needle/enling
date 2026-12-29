# -*- coding: utf-8 -*-
"""把日常 Chrome「Default」配置同步到**非默认**自动化目录。

为什么
------
Chrome 136+：默认 ``User Data`` 上禁用 DevTools / remote debugging
（含 Playwright 的 ``remote-debugging-pipe``）。自动化必须用别的
``--user-data-dir``，否则 ``launch_persistent_context`` 会卡死超时。

同时又要「像人工用过的浏览器」：启动前把日常 ``Default`` 里的 Cookie /
登录态等拷到自动化目录（跳过 Cache 等大目录），再打开那份拷贝。

标准库
------
"""

from __future__ import annotations

# os：读同步开关。
import os

# shutil：拷贝 profile。
import shutil

# time：记录耗时。
import time

# Path：源/目标目录。
from pathlib import Path

# typing：摘要。
from typing import Any, Callable, Iterable

from .cdp import default_chrome_user_data_dir
from .cookies import BrowserSessionError
from .launch import chrome_profile_locked


class ProfileSyncError(BrowserSessionError):
    """日常 profile 同步失败。"""


# 跳过缓存类目录，加快拷贝且不影响登录 Cookie
_SKIP_DIR_NAMES = {
    "Cache",
    "Code Cache",
    "GPUCache",
    "GrShaderCache",
    "ShaderCache",
    "Service Worker",
    "blob_storage",
    "File System",
    "optimization_guide_hint_cache_store",
    "Crashpad",
    "BrowserMetrics",
    "Safe Browsing",
    "JumpListIconsMostVisited",
    "JumpListIconsRecentClosed",
}


# 全项目共用的自动化 Chrome 用户目录（中性名，不绑某个业务）
DEFAULT_AUTOMATION_PROFILE_DIRNAME = ".chrome_automation_profile"

# 历史目录名：存在且新目录尚无时尝试改名迁过去
_LEGACY_AUTOMATION_PROFILE_DIRNAMES = (
    ".doudian_chrome_profile",
    ".fnyunhao_chrome_debug_profile",
    ".chrome_debug_profile",
    ".bianjie_chrome_profile",
)


def automation_user_data_dir() -> Path:
    """全项目共用的非默认 Chrome 目录（可开调试；默认同步自日常 Default）。

    解析顺序
    --------
    1. ``CHROME_USER_DATA_DIR`` / ``CHROME_AUTOMATION_USER_DATA_DIR``
       （兼容旧名 ``DOUDIAN_CHROME_USER_DATA_DIR``）
    2. 仓库根 ``.chrome_automation_profile``
    3. 若仅有旧目录：未锁定则改名为统一目录；锁定则暂用旧路径
    """
    raw = (
        os.getenv("CHROME_USER_DATA_DIR")
        or os.getenv("CHROME_AUTOMATION_USER_DATA_DIR")
        or os.getenv("DOUDIAN_CHROME_USER_DATA_DIR")
        or ""
    ).strip()
    if raw:
        return Path(raw)

    # 独立包也附着设备的统一浏览器，应用升级不能切换 Chrome 用户目录。
    from taskhub_core.envload import repo_root
    root = repo_root()
    preferred = root / DEFAULT_AUTOMATION_PROFILE_DIRNAME
    if preferred.exists():
        return preferred

    for name in _LEGACY_AUTOMATION_PROFILE_DIRNAMES:
        legacy = root / name
        if not legacy.is_dir():
            continue
        # 正在被 Chrome 占用时不要 rename，否则会话会坏
        if chrome_profile_locked(legacy):
            return legacy
        try:
            legacy.rename(preferred)
            return preferred
        except OSError:
            return legacy

    return preferred


def _ignore_heavy(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n in _SKIP_DIR_NAMES}


def sync_daily_default_profile(
    dest_user_data: str | Path | None = None,
    *,
    force: bool | None = None,
) -> dict[str, Any]:
    """把日常 ``User Data/Default`` 同步到自动化目录。

    :param force: True 强制覆盖；None 时读 ``DOUDIAN_CHROME_SYNC_PROFILE``
        （默认：目标不存在 Default 则同步，已存在则跳过；``1`` 强制）
    """
    daily_root = default_chrome_user_data_dir()
    if daily_root is None or not daily_root.is_dir():
        raise ProfileSyncError("找不到本机日常 Chrome User Data 目录")

    src_default = daily_root / "Default"
    dest_root = Path(dest_user_data) if dest_user_data else automation_user_data_dir()
    dest_default = dest_root / "Default"

    # 先决定是否真要拷贝；已有自动化 Default 且非强制时，不碰日常 Chrome（可开着）
    if force is None:
        flag = (os.getenv("DOUDIAN_CHROME_SYNC_PROFILE") or "").strip().lower()
        if flag in {"1", "true", "yes", "on", "force"}:
            force = True
        elif flag in {"0", "false", "no", "off", "never"}:
            force = False
        else:
            force = not dest_default.is_dir()

    if dest_default.is_dir() and not force:
        return {
            "ok": True,
            "synced": False,
            "reason": "dest_exists",
            "source": str(src_default),
            "dest": str(dest_default),
        }

    if chrome_profile_locked(daily_root):
        raise ProfileSyncError(
            "日常 Chrome 正在运行，无法读取 User Data。"
            "请先完全退出 Chrome（含托盘）再重试。"
            f"\nsource={daily_root}"
        )

    if not src_default.is_dir():
        raise ProfileSyncError(f"日常 profile 缺少 Default 目录: {src_default}")

    dest_root.mkdir(parents=True, exist_ok=True)
    # Local State：Chrome 多 profile 元数据，有则一并带上
    local_state = daily_root / "Local State"
    if local_state.is_file():
        shutil.copy2(local_state, dest_root / "Local State")

    t0 = time.time()
    if dest_default.exists():
        shutil.rmtree(dest_default, ignore_errors=True)
    shutil.copytree(
        src_default,
        dest_default,
        ignore=_ignore_heavy,
        dirs_exist_ok=True,
    )
    return {
        "ok": True,
        "synced": True,
        "source": str(src_default),
        "dest": str(dest_default),
        "elapsed_sec": round(time.time() - t0, 2),
    }
