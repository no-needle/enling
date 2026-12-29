"""按「电脑 + 浏览器」落库 / 读取 deviceId。

为什么要落库，而不是每次现算？
    前端指纹依赖真实浏览器环境（canvas/WebGL/字体等），纯 Python 算不准。
    同一台电脑 + 同一种浏览器，指纹基本稳定；采集一次写入本地库，
    之后用配置 `BIANJIE_MACHINE` + `BIANJIE_BROWSER` 查找即可。

库文件
------
默认 `bianjie/.bianjie_devices.json`（与本包同目录，gitignore）。结构示例::

    {
      "version": 1,
      "devices": [
        {
          "machine": "DESKTOP-ABC",
          "browser": "chrome",
          "device_id": "AAAA...,BBBB...",
          "collected_at": "2026-11-19T10:00:00+00:00",
          "source": "playwright-chrome"
        }
      ]
    }

查找优先级（见 resolve_device_id）
--------------------------------
1. 显式 `BIANJIE_DEVICE_ID`（最高优先级，便于临时覆盖）
2. 设备库中 `(machine, browser)` 命中记录
3. 找不到 → 提示先执行 `python -m bianjie device collect --browser chrome`

标准库
------
- json：读写设备库
- platform：取主机名作为默认 machine
- pathlib：路径
- datetime：采集时间戳
"""

from __future__ import annotations

# datetime：记录采集时间，方便排查“这条指纹是什么时候采的”。
from datetime import datetime, timezone

# json：设备库存成可读 JSON，便于人工检查、备份。
import json

# platform：platform.node() 返回主机名，用作“哪台电脑”的默认标识。
import platform

# Path：跨平台路径。
from pathlib import Path

from typing import Any

# 设备库与 Session 一样落在 bianjie/ 包目录，避免散落在仓库根。
# 设备库仍落在包根 bianjie/，与 Session 文件同级（不进 device/ 子目录）。
from taskhub_core.envload import platform_state_dir  # 会话和设备库跟随设备根目录，不能写入 SDK 安装位置。

_PACKAGE_DIR = platform_state_dir("bianjie")
DEFAULT_DEVICES_PATH = _PACKAGE_DIR / ".bianjie_devices.json"
SUPPORTED_BROWSERS = ("chrome", "msedge", "chromium", "firefox", "webkit")


def default_machine() -> str:
    """当前电脑标识：主机名。可用环境变量 BIANJIE_MACHINE 覆盖。"""
    return platform.node() or "unknown-machine"


def normalize_browser(browser: str) -> str:
    """统一浏览器名，区分本机 Chrome 与 Playwright Chromium。

    - chrome / google-chrome → chrome（系统 Google Chrome）
    - edge / msedge → msedge（系统 Edge）
    - chromium / firefox / webkit 保持原名
    """
    name = (browser or "").strip().lower()
    if name in {"chrome", "google-chrome", "googlechrome"}:
        return "chrome"
    if name in {"msedge", "edge", "microsoft-edge"}:
        return "msedge"
    if name not in {"chromium", "firefox", "webkit"}:
        raise ValueError(
            f"unsupported browser: {browser!r}. 可选: chrome/msedge/chromium/firefox/webkit"
        )
    return name


def _empty_store() -> dict[str, Any]:
    return {"version": 1, "devices": []}


def load_store(path: str | Path | None = None) -> dict[str, Any]:
    """读取设备库；文件不存在则返回空结构。"""
    target = Path(path) if path is not None else DEFAULT_DEVICES_PATH
    if not target.is_file():
        return _empty_store()
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return _empty_store()
    data.setdefault("version", 1)
    data.setdefault("devices", [])
    return data


def save_store(store: dict[str, Any], path: str | Path | None = None) -> Path:
    """写回设备库。"""
    target = Path(path) if path is not None else DEFAULT_DEVICES_PATH
    # 首次登录时设备状态目录可能还不存在。
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def upsert_device(
    *,
    device_id: str,
    machine: str | None = None,
    browser: str = "chrome",
    source: str = "playwright-chrome",
    path: str | Path | None = None,
) -> dict[str, Any]:
    """插入或更新一条「电脑+浏览器 → deviceId」记录。

    同一 (machine, browser) 只保留最新一条，避免库膨胀。
    """
    machine_id = (machine or default_machine()).strip()
    browser_id = normalize_browser(browser)
    device_id = device_id.strip()
    if not device_id or "," not in device_id:
        raise ValueError("device_id 格式异常，期望两段哈希用逗号连接")

    store = load_store(path)
    devices: list[dict[str, Any]] = list(store.get("devices") or [])
    # 去掉同键旧记录
    devices = [
        d
        for d in devices
        if not (
            str(d.get("machine", "")).strip() == machine_id
            and normalize_browser(str(d.get("browser", "chrome"))) == browser_id
        )
    ]
    record = {
        "machine": machine_id,
        "browser": browser_id,
        "device_id": device_id,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
    }
    devices.append(record)
    store["devices"] = devices
    save_store(store, path)
    return record


def lookup_device_id(
    *,
    machine: str | None = None,
    browser: str = "chrome",
    path: str | Path | None = None,
) -> str | None:
    """按电脑+浏览器查找 deviceId；没有则返回 None。"""
    machine_id = (machine or default_machine()).strip()
    browser_id = normalize_browser(browser)
    store = load_store(path)
    for item in store.get("devices") or []:
        if (
            str(item.get("machine", "")).strip() == machine_id
            and normalize_browser(str(item.get("browser", "chrome"))) == browser_id
        ):
            value = str(item.get("device_id", "")).strip()
            return value or None
    return None


def list_devices(path: str | Path | None = None) -> list[dict[str, Any]]:
    """列出库中全部设备记录。"""
    return list(load_store(path).get("devices") or [])


def resolve_device_id(
    *,
    explicit: str | None = None,
    machine: str | None = None,
    browser: str | None = None,
    path: str | Path | None = None,
) -> str:
    """按配置解析最终用于登录的 deviceId。

    参数一般来自环境变量：
        explicit ← BIANJIE_DEVICE_ID
        machine  ← BIANJIE_MACHINE（默认主机名）
        browser  ← BIANJIE_BROWSER（默认 chrome，即本机 Google Chrome）
    """
    if explicit and explicit.strip():
        return explicit.strip()

    machine_id = (machine or default_machine()).strip()
    browser_id = normalize_browser(browser or "chrome")
    found = lookup_device_id(machine=machine_id, browser=browser_id, path=path)
    if found:
        return found

    raise LookupError(
        f"设备库中没有 machine={machine_id!r} browser={browser_id!r} 的记录。"
        f"请先执行: python -m bianjie device collect --browser {browser_id}"
        f"（或设置 BIANJIE_DEVICE_ID 临时覆盖）"
    )
