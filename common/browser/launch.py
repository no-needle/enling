# -*- coding: utf-8 -*-
"""确保本机 Chrome 以 CDP 调试端口可用（探测 → 必要时拉起）。

为什么单独做
------------
上架 / 采签走 ``connect_over_cdp``，要附着**人工日常使用过的 Chrome**
（同一 ``User Data``，保留登录 Cookie / 历史），**不要**另开空白调试 profile。

取舍
----
- 默认 ``user_data_dir`` = 系统日常目录（Windows：``%LOCALAPPDATA%\\Google\\Chrome\\User Data``）
- 若日常 Chrome 已在跑且未开调试口：无法二次附着，会提示先完全退出后再由本模块带端口拉起
- 仅当 ``CHROME_ISOLATED_PROFILE=1`` / ``DOUDIAN_CHROME_ISOLATED_PROFILE=1``
  （或显式传入目录）才用仓库旁自动化 profile（``.chrome_automation_profile``）

知识点
------
- CDP HTTP：``GET {cdp}/json/version`` 通了即可附着
- ``SingletonLock``：日常 profile 已被占用时不能再起第二份
- 进程：``subprocess.Popen`` 后台启动；后续步骤各自 ``connect_over_cdp``

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读 CHROME_* / 本机路径。
import os

# re：从 CDP URL 抽端口。
import re

# shutil：which 找 chrome。
import shutil

# subprocess：后台启动 Chrome。
import subprocess

# sys：按平台拼默认安装路径。
import sys

# time：探测轮询。
import time

# Path：profile / chrome.exe。
from pathlib import Path

# typing：摘要。
from typing import Any

# urllib.request：无第三方依赖探测 CDP HTTP（比先装 playwright 更轻）。
from urllib.error import URLError
from urllib.request import urlopen

from .cdp import default_chrome_user_data_dir
from .cookies import BrowserSessionError


class ChromeLaunchError(BrowserSessionError):
    """无法探测或拉起带调试端口的 Chrome。"""


def parse_cdp_port(cdp_url: str, *, default: int = 9222) -> int:
    """从 ``http://127.0.0.1:9222`` 解析端口；解析失败回落 default。"""
    m = re.search(r":(\d+)(?:/|$)", (cdp_url or "").strip())
    if not m:
        return int(default)
    try:
        return int(m.group(1))
    except ValueError:
        return int(default)


def probe_cdp(cdp_url: str, *, timeout_sec: float = 2.0) -> bool:
    """``/json/version`` 可访问则视为 CDP 已就绪。"""
    base = (cdp_url or "").strip().rstrip("/")
    if not base:
        return False
    url = f"{base}/json/version"
    try:
        with urlopen(url, timeout=max(0.2, float(timeout_sec))) as resp:  # noqa: S310
            return int(getattr(resp, "status", 200) or 200) < 400
    except (URLError, OSError, ValueError, TimeoutError):
        return False


def find_chrome_executable(explicit: str | Path | None = None) -> Path | None:
    """解析 Chrome 可执行文件路径。

    顺序：参数 → ``CHROME_PATH`` / ``DOUDIAN_CHROME_PATH`` → ``PATH`` which
    → 各平台常见安装目录。
    """
    candidates: list[Path] = []
    if explicit is not None and str(explicit).strip():
        candidates.append(Path(str(explicit).strip()))
    for key in ("CHROME_PATH", "DOUDIAN_CHROME_PATH"):
        raw = (os.getenv(key) or "").strip()
        if raw:
            candidates.append(Path(raw))
    which = shutil.which("chrome") or shutil.which("google-chrome")
    if which:
        candidates.append(Path(which))
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        for root in (local, pf, pf86):
            if not root:
                continue
            candidates.append(
                Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
            )
    elif sys.platform == "darwin":
        candidates.append(
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        )
    else:
        for name in (
            "google-chrome-stable",
            "google-chrome",
            "chromium-browser",
            "chromium",
        ):
            w = shutil.which(name)
            if w:
                candidates.append(Path(w))

    seen: set[str] = set()
    for path in candidates:
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            return path
    return None


def isolated_debug_user_data_dir(package: str = "") -> Path:
    """仓库旁自动化 Chrome 目录（全项目共用，不再按业务拆分）。

    ``package`` 参数保留兼容，**忽略**；统一走 ``automation_user_data_dir()``。
    """
    _ = package
    # 延迟导入：避免 launch ↔ profile_sync 循环依赖在模块加载期炸开
    from .profile_sync import automation_user_data_dir

    return automation_user_data_dir()


def _isolated_profile_enabled() -> bool:
    for key in ("CHROME_ISOLATED_PROFILE", "DOUDIAN_CHROME_ISOLATED_PROFILE"):
        if (os.getenv(key) or "").strip().lower() in {"1", "true", "yes", "on"}:
            return True
    return False


def resolve_user_data_dir(
    explicit: str | Path | None = None,
    *,
    prefer_default_profile: bool = True,
) -> Path:
    """解析要附着/拉起的 Chrome 用户目录。

    优先级
    ------
    1. 参数 ``explicit``
    2. ``CHROME_USER_DATA_DIR`` / ``CHROME_AUTOMATION_USER_DATA_DIR``
       （兼容 ``DOUDIAN_CHROME_USER_DATA_DIR``）
    3. 日常默认 ``User Data``（保留人工登录 / 历史）——上架默认走这条
    4. 仅当 ``prefer_default_profile=False`` 或隔离开关打开时，
       用全项目共用的 ``.chrome_automation_profile``
    """
    if explicit is not None and str(explicit).strip():
        return Path(str(explicit).strip())

    raw = (
        os.getenv("CHROME_USER_DATA_DIR")
        or os.getenv("CHROME_AUTOMATION_USER_DATA_DIR")
        or os.getenv("DOUDIAN_CHROME_USER_DATA_DIR")
        or ""
    ).strip()
    if raw:
        return Path(raw)

    if prefer_default_profile and not _isolated_profile_enabled():
        daily = default_chrome_user_data_dir()
        if daily is not None:
            return daily

    return isolated_debug_user_data_dir()


# 兼容旧名：历史调用方曾用 default_debug_user_data_dir 表示「拉起用的目录」
def default_debug_user_data_dir(package: str = "") -> Path:
    """兼容旧 API：默认改为日常 User Data；隔离模式见 ``isolated_debug_user_data_dir``。"""
    _ = package
    return resolve_user_data_dir(prefer_default_profile=True)


def chrome_profile_locked(user_data_dir: str | Path) -> bool:
    """日常 profile 是否已被其它 Chrome 占用（存在 SingletonLock）。"""
    root = Path(user_data_dir)
    # Windows 上 SingletonLock 常为 junction/symlink；存在即视为占用
    for name in ("SingletonLock", "lockfile", "SingletonCookie"):
        if (root / name).exists():
            return True
    return False


def launch_chrome_with_cdp(
    *,
    cdp_url: str,
    user_data_dir: str | Path | None = None,
    chrome_path: str | Path | None = None,
    extra_args: list[str] | None = None,
    prefer_default_profile: bool = True,
) -> dict[str, Any]:
    """后台启动带 ``--remote-debugging-port`` 的本机 Chrome。

    默认使用日常 ``User Data``，以复用人工登录态；不要另起空白 profile。
    """
    port = parse_cdp_port(cdp_url)
    exe = find_chrome_executable(chrome_path)
    if exe is None:
        raise ChromeLaunchError(
            "找不到本机 Google Chrome。请安装 Chrome，或设置 CHROME_PATH / "
            "DOUDIAN_CHROME_PATH 指向 chrome.exe。"
        )
    profile = resolve_user_data_dir(
        user_data_dir, prefer_default_profile=prefer_default_profile
    )
    profile.mkdir(parents=True, exist_ok=True)

    if chrome_profile_locked(profile) and not probe_cdp(cdp_url):
        # 日常 Chrome 已开但没调试口：不能再起第二份同目录，也不能 CDP 附着
        raise ChromeLaunchError(
            "日常 Chrome 已在运行，且调试端口未开启，无法附着。"
            f"\n请先完全退出 Chrome（托盘图标也要退出），再重试；"
            f"任务会用同一用户目录重新打开并开启 --remote-debugging-port={port}。"
            f"\nuser_data_dir={profile}"
        )

    # 取舍：不用 Playwright launch_persistent_context，
    # 因为后续多个步骤（ensure_login / risk）各自 connect_over_cdp，
    # 需要「独立常驻」的 Chrome，而不是由本进程持有 browser 对象。
    args = [
        str(exe),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={str(profile.resolve())}",
        "--profile-directory=Default",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-popup-blocking",
    ]
    if extra_args:
        args.extend(str(a) for a in extra_args)

    creationflags = 0
    if sys.platform == "win32":
        # DETACHED_PROCESS：父进程退出后 Chrome 仍可继续
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )

    try:
        proc = subprocess.Popen(  # noqa: S603
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=(sys.platform != "win32"),
        )
    except OSError as exc:
        raise ChromeLaunchError(f"启动 Chrome 失败: {exc}") from exc

    return {
        "ok": True,
        "pid": proc.pid,
        "chrome": str(exe),
        "user_data_dir": str(profile.resolve()),
        "cdp_url": cdp_url.strip().rstrip("/"),
        "port": port,
        "args": args,
        "prefer_default_profile": prefer_default_profile,
    }


def ensure_chrome_cdp(
    cdp_url: str,
    *,
    user_data_dir: str | Path | None = None,
    chrome_path: str | Path | None = None,
    wait_sec: float = 45,
    poll_sec: float = 0.5,
    auto_launch: bool = True,
    prefer_default_profile: bool = True,
) -> dict[str, Any]:
    """CDP 已通直接返回；否则可选拉起**日常** Chrome 并等到 ``/json/version`` 就绪。"""
    url = (cdp_url or "").strip()
    if not url:
        raise ChromeLaunchError("未设置 CDP URL（如 http://127.0.0.1:9222）")

    if probe_cdp(url):
        return {
            "ok": True,
            "launched": False,
            "cdp_url": url.rstrip("/"),
            "ready": True,
            "user_data_dir": str(
                resolve_user_data_dir(
                    user_data_dir, prefer_default_profile=prefer_default_profile
                )
            ),
        }

    if not auto_launch:
        port = parse_cdp_port(url)
        profile = resolve_user_data_dir(
            user_data_dir, prefer_default_profile=prefer_default_profile
        )
        raise ChromeLaunchError(
            f"CDP 不可用：{url!r}。\n"
            f"请退出日常 Chrome 后，用同一用户目录启动并开调试口，例如：\n"
            f'  chrome.exe --remote-debugging-port={port} '
            f'--user-data-dir="{profile}" --profile-directory=Default'
        )

    launched = launch_chrome_with_cdp(
        cdp_url=url,
        user_data_dir=user_data_dir,
        chrome_path=chrome_path,
        prefer_default_profile=prefer_default_profile,
    )
    deadline = time.time() + max(1.0, float(wait_sec))
    while time.time() < deadline:
        if probe_cdp(url):
            return {
                "ok": True,
                "launched": True,
                "ready": True,
                **launched,
            }
        time.sleep(max(0.2, float(poll_sec)))

    raise ChromeLaunchError(
        f"已用日常用户目录启动 Chrome（pid={launched.get('pid')}），"
        f"但在 {wait_sec}s 内仍无法访问 CDP {url!r}。\n"
        f"profile={launched.get('user_data_dir')}\n"
        "若本机 Chrome 版本对默认 User Data 禁用了远程调试，"
        "请先完全退出 Chrome 再重试；或设置 DOUDIAN_CHROME_USER_DATA_DIR "
        "指向可开调试口的配置目录。"
    )


def ensure_automation_chrome_cdp(
    cdp_url: str | None = None,
    *,
    chrome_path: str | Path | None = None,
    wait_sec: float = 45,
    poll_sec: float = 0.5,
    auto_launch: bool = True,
) -> dict[str, Any]:
    """确保**自动化 profile** 上的 CDP 可用（全项目运行期浏览器硬性入口）。

    与 ``ensure_chrome_cdp(..., prefer_default_profile=True)`` 区分：
    后者可拉日常 User Data（Cookie 同步等）；本函数固定
    ``automation_user_data_dir()`` + ``prefer_default_profile=False``，
    供抖店上架窗、蜂鸟换票等同进程附着。

    CDP：``cdp_url`` → ``common.defaults.resolve_cdp_url``（含 ``CHROME_CDP``）。
    """
    from common.defaults import resolve_cdp_url
    from .profile_sync import automation_user_data_dir

    url = resolve_cdp_url(cdp_url)
    profile = automation_user_data_dir()
    return ensure_chrome_cdp(
        url,
        user_data_dir=profile,
        chrome_path=chrome_path,
        wait_sec=wait_sec,
        poll_sec=poll_sec,
        auto_launch=auto_launch,
        prefer_default_profile=False,
    )
