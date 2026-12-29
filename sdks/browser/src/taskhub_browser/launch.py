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


def _chrome_pids_on_port(port: int) -> list[int]:
    """列出**占着指定 CDP 端口**的 chrome.exe 进程号。

    两种识别方式取并集，避免漏：

    1. ``--remote-debugging-port=<port>`` 出现在命令行里 —— 最准，直接命中
       「谁在提供 CDP」；
    2. TCP 端口处于 LISTENING 且拥有者是 chrome.exe —— 兜底，覆盖命令行
       被截断或读取失败的情况。
    """
    pids: set[int] = set()

    # ① 命令行匹配。**Windows 走 PowerShell CIM，不用 wmic**（2026-12-09 修）。
    #
    # ``wmic`` 从 Windows 11 24H2 起被移出系统（实测本机 10.0.26300 已没有），
    # 调它会抛 ``FileNotFoundError``；而下面有 ``except: pass`` 兜底，
    # 于是**静默失效**——清场看起来执行了，其实一个 pid 都没找到。
    #
    # 用 ``Get-CimInstance Win32_Process`` 替代，Win10/11 都自带，字段一致。
    try:
        if sys.platform.startswith("win"):
            ps = (
                "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" "
                "| Where-Object { $_.CommandLine -like '*--remote-debugging-port=*' } "
                "| ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"
            )
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                capture_output=True, text=True, timeout=20,
            ).stdout
            marker = f"--remote-debugging-port={port}"
            for line in out.splitlines():
                # 形如: <pid>\t<commandline>
                pid_text, _, cmdline = line.partition("\t")
                if marker in cmdline and pid_text.strip().isdigit():
                    pids.add(int(pid_text.strip()))
        else:
            out = subprocess.run(
                ["ps", "-eo", "pid=,args="], capture_output=True, text=True, timeout=10
            ).stdout
            marker = f"--remote-debugging-port={port}"
            for line in out.splitlines():
                if marker not in line:
                    continue
                head = line.split(None, 1)[0].strip()
                if head.isdigit():
                    pids.add(int(head))
    except Exception:  # noqa: BLE001 — 拿不到就靠第 ② 步
        pass

    # ② 端口 LISTENING 的拥有者
    try:
        if sys.platform.startswith("win"):
            out = subprocess.run(
                ["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True, timeout=10
            ).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) < 5:
                    continue
                local, state, pid_text = parts[1], parts[3], parts[4]
                if f":{port}" not in local or state.upper() != "LISTENING":
                    continue
                if pid_text.isdigit():
                    pids.add(int(pid_text))
    except Exception:  # noqa: BLE001
        pass

    return sorted(pids)


def close_chrome_on_cdp_port(
    cdp_url: str,
    *,
    keep_user_data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """关掉占用该 CDP 端口的 Chrome，为「换 profile 重新拉起」清场。

    为什么需要
    ----------
    ``pdd.login.browser_login`` 想用**账号专属** profile
    （``.chrome_profiles/<账号>``）起 Chrome，但 9222 端口通常已被
    ``.chrome_automation_profile`` 的那个 Chrome 占着。端口只有一个，
    后者起不来，``ensure_chrome_cdp`` 就只能附着到已有进程上——
    结果是「想用 A 的 profile，实际用的是 B 的」，登录态互相污染。

    清掉占用者再起，profile 才是自己那份。

    :param keep_user_data_dir: 若占用者的 ``--user-data-dir`` 与它相同，
        **不关**（已经是要用那份 profile，关掉纯属浪费一次冷启动）。
    :return: ``{"closed": [pid...], "kept": pid|None, "port": int}``
    """
    port = parse_cdp_port(cdp_url)
    pids = _chrome_pids_on_port(port)
    if not pids:
        return {"closed": [], "kept": None, "port": port}

    keep = str(keep_user_data_dir or "").strip()
    closed: list[int] = []
    kept: int | None = None

    for pid in pids:
        if keep:
            try:
                # 同样不用 wmic（Win11 24H2 起已移除），走 PowerShell CIM。
                if sys.platform.startswith("win"):
                    out = subprocess.run(
                        [
                            "powershell", "-NoProfile", "-NonInteractive", "-Command",
                            f"(Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\").CommandLine",
                        ],
                        capture_output=True, text=True, timeout=20,
                    ).stdout
                else:
                    out = subprocess.run(
                        ["ps", "-p", str(pid), "-o", "args="],
                        capture_output=True, text=True, timeout=10,
                    ).stdout
                if keep in out:
                    kept = pid
                    continue
            except Exception:  # noqa: BLE001 — 读不到就当需要关
                pass
        try:
            # /T 连子进程一起收（Chrome 是一棵树），/F 强制
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"]
                if sys.platform.startswith("win")
                else ["kill", "-9", str(pid)],
                capture_output=True, text=True, timeout=15,
            )
            closed.append(pid)
        except Exception:  # noqa: BLE001 — 单个失败不影响其余
            continue

    if closed:
        # 端口释放需要一点时间，不然紧接着的 ensure_chrome_cdp 会误判"还占着"
        for _ in range(20):
            if not probe_cdp(f"http://127.0.0.1:{port}", timeout_sec=0.3):
                break
            time.sleep(0.25)

    return {"closed": closed, "kept": kept, "port": port}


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


def _chrome_paths_from_windows_registry() -> list[Path]:
    """从注册表 App Paths 读 Chrome（服务/计划任务进程常缺 PROGRAMFILES 扫描结果）。

    与 Playwright ``channel=chrome`` 同源思路：优先机器安装登记路径，
    避免调度器环境下只靠环境变量拼目录却找不到 chrome.exe。
    """
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return []

    found: list[Path] = []
    key_paths = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
    )
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in key_paths:
            try:
                with winreg.OpenKey(hive, sub) as key:
                    value, _ = winreg.QueryValueEx(key, None)
            except OSError:
                continue
            text = str(value or "").strip().strip('"')
            if text:
                found.append(Path(text))
    return found


def find_chrome_executable(explicit: str | Path | None = None) -> Path | None:
    """解析 Chrome 可执行文件路径。

    顺序：参数 → 各业务 ``*_CHROME_PATH`` / ``CHROME_PATH`` → ``PATH`` which
    → Windows 注册表 App Paths → 各平台常见安装目录。
    """
    candidates: list[Path] = []
    if explicit is not None and str(explicit).strip():
        candidates.append(Path(str(explicit).strip()))
    # 天猫/拼多多与抖店共用同一启动器；业务 .env 里常只写各自前缀。
    for key in (
        "CHROME_PATH",
        "DOUDIAN_CHROME_PATH",
        "TMALL_CHROME_PATH",
        "PDD_CHROME_PATH",
    ):
        raw = (os.getenv(key) or "").strip()
        if raw:
            candidates.append(Path(raw))
    which = (
        shutil.which("chrome")
        or shutil.which("chrome.exe")
        or shutil.which("google-chrome")
    )
    if which:
        candidates.append(Path(which))
    candidates.extend(_chrome_paths_from_windows_registry())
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
            # 部分机器只装了 Chrome Beta / Dev，Playwright channel 也能用到。
            candidates.append(
                Path(root) / "Google" / "Chrome Beta" / "Application" / "chrome.exe"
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
        try:
            key = str(path.resolve()) if path.exists() else str(path)
        except OSError:
            key = str(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            if path.is_file():
                return path
        except OSError:
            continue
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


def _windows_marker_busy(marker: Path) -> bool:
    """独占打开已有文件（不写、不创建）。共享冲突或权限不明时按占用处理。"""
    import ctypes
    from ctypes import wintypes as wt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    open_file.restype = wt.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wt.HANDLE]
    close.restype = wt.BOOL
    # GENERIC_READ, share=0, OPEN_EXISTING。Chrome 正持有的锁不可独占打开。
    handle = open_file(str(marker), 0x80000000, 0, None, 3, 0, None)
    if handle == wt.HANDLE(-1).value:
        return ctypes.get_last_error() not in (2, 3)  # 文件/目录已不存在
    close(handle)
    return False


def _windows_profile_running(profile: Path, *, port: int | None = None) -> bool:
    """只比较 Chrome 主进程的完整目录，不因其它店铺或日常窗口而误判。"""
    script = (
        "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.CommandLine -notmatch '--type=' } | "
        "ForEach-Object { if (!$_.CommandLine) { throw 'missing command line' }; $_.CommandLine }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, encoding="utf-8", check=True, timeout=8,
        )
        for line in result.stdout.splitlines():
            if port is not None and not re.search(rf'(?:^|\s)"?--remote-debugging-port={port}"?(?:\s|$)', line):
                continue
            match = re.search(
                r'(?i)(?:^|\s)(?:"--user-data-dir=([^"]+)"|--user-data-dir(?:=|\s+)(?:"([^"]+)"|([^\s"]+)))',
                line,
            )
            if match and Path(next(v for v in match.groups() if v)).resolve() == profile.resolve():
                return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return port is None  # 未知时按占用处理，但不能确认可复用
    return False


def _launch_profile_busy(profile: Path, *, isolated: bool) -> bool:
    # 仅针对 Windows 独立启动。日常目录、跨平台符号锁和同步工具保持保守判断。
    if not isolated or sys.platform != "win32":
        return chrome_profile_locked(profile)
    if not chrome_profile_locked(profile):
        return False
    daily = default_chrome_user_data_dir()
    if daily is not None and profile.resolve() == Path(daily).resolve():
        return chrome_profile_locked(profile)
    # Windows 异常退出可能留下 lockfile；不要删除它或绕过 Chrome 自身的单实例保护。
    for name in ("lockfile", "SingletonLock", "SingletonCookie"):
        marker = profile / name
        if marker.is_symlink() or _windows_marker_busy(marker):
            return True
    return _windows_profile_running(profile)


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
            "DOUDIAN_CHROME_PATH / TMALL_CHROME_PATH / PDD_CHROME_PATH "
            "指向 chrome.exe。"
        )
    profile = resolve_user_data_dir(
        user_data_dir, prefer_default_profile=prefer_default_profile
    )
    profile.mkdir(parents=True, exist_ok=True)

    if _launch_profile_busy(profile, isolated=not prefer_default_profile):
        # 上一次进程可能正在退出，或同一窗口的调试口还在初始化。
        for _ in range(6):
            if probe_cdp(cdp_url, timeout_sec=0.3):
                if sys.platform == "win32" and not prefer_default_profile and not _windows_profile_running(profile, port=port):
                    raise ChromeLaunchError(f"端口 {port} 已就绪，但未确认属于当前目录：{profile.resolve()}")
                return {"ok": True, "launched": False, "ready": True, "port": port,
                        "cdp_url": cdp_url.rstrip("/"), "user_data_dir": str(profile.resolve())}
            time.sleep(0.5)
        if _launch_profile_busy(profile, isolated=not prefer_default_profile):
            raise ChromeLaunchError(
                f"Chrome 用户目录仍被占用或无法确认锁已释放，调试端口 {port} 未就绪。"
                f"请只退出使用该目录的 Chrome 后重试，无需关闭其他窗口。"
                f"\nuser_data_dir={profile.resolve()}"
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

    if not prefer_default_profile:
        raise ChromeLaunchError(
            f"Chrome 调试端口 {parse_cdp_port(url)} 在 {wait_sec}s 内未就绪。"
            f"请检查端口冲突或同目录窗口：{launched.get('user_data_dir')}"
        )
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

    CDP：``cdp_url`` → ``taskhub_core.defaults.resolve_cdp_url``（含 ``CHROME_CDP``）。
    """
    from taskhub_core.defaults import resolve_cdp_url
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
