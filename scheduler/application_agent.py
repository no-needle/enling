"""完整 Worker 在空闲期同步签名应用。密钥仅保存在设备，计划只携带版本和配置别名。"""
import json  # 比较安装包清单与管理员选定的版本。
import os  # 获取设备信任锚与离线安装配置。
from pathlib import Path  # 版本与应用分别限定路径。
import re  # 配置名称不允许包含目录分隔符。
from tempfile import TemporaryDirectory  # 下载和配置指针先落临时文件。
import time  # 单调时钟限制轮询频率。
from zipfile import ZipFile  # 验签后才解析应用身份。

import enling_plugins as pkg
from taskhub_core.envload import _app_dir, _app_values, repo_root
from taskhub_runtime.versions import _valid, active_release
from taskhub_runtime.installer import _stage, _activate


def _sync_application(agent, item):
    name, version, sha, profile = (item[k] for k in ("name", "version", "sha", "profile"))
    if (not _valid(name, version) or name.startswith("plugin_") or not re.fullmatch("[a-f0-9]{64}", sha)
            or not re.fullmatch("[a-zA-Z0-9_-]{0,64}", profile)):
        raise ValueError("应用下发信息无效")
    if not os.getenv("ENLING_PLUGIN_PUBLIC_KEY") and os.getenv("ENLING_PLUGIN_SYNC") != "1":
        raise ValueError("未配置应用发行公钥")
    root = repo_root()
    base = _app_dir(root, name, installed=True)
    selected = base / "profiles" / profile if profile else base
    pointer = base / "bindings" / version
    if selected.resolve() != selected or pointer.resolve() != pointer or (profile and not selected.is_dir()):
        raise ValueError("应用配置不存在或路径无效")
    current = active_release(name)
    if (current and current.name == version and (current / "ready").read_text("ascii") == sha
            and (pointer.read_text("utf8") if pointer.exists() else "") == profile):
        return
    with TemporaryDirectory() as folder:
        path = Path(folder) / "application.zip"
        data = agent.call("applications/download", sha=sha)
        if pkg.digest(data) != sha:
            raise ValueError("应用摘要校验失败")
        path.write_bytes(data)
        pkg.runtime.verify(path)
        with ZipFile(path) as archive:
            manifest = json.loads(archive.read("app.json"))
        if (manifest["app_id"], manifest["version"], manifest.get("environment_scope")) != (name, version, "application"):
            raise ValueError("签名应用与分发计划不一致")
        _app_values(selected, manifest)
        if _stage(path, wheelhouse=root / "wheelhouse") != (name, version):
            raise ValueError("安装身份不一致")
    # 安装和自检完成后才切换。失败时还原这个版本原来的配置绑定。
    pointer.parent.mkdir(parents=True, exist_ok=True)
    previous = pointer.read_bytes() if pointer.exists() else None
    with TemporaryDirectory(dir=pointer.parent) as tmp:
        draft = Path(tmp) / "binding"
        draft.write_text(profile, "utf8")
        draft.replace(pointer)
        try:
            _activate(name, version)
        except Exception:
            if previous is None:
                pointer.unlink()
            else:
                draft.write_bytes(previous)
                draft.replace(pointer)
            raise


def _poll_applications(agent):
    if not agent.key or time.monotonic() < getattr(agent, "_next_application", 0):
        return
    agent._next_application = time.monotonic() + 60
    for item in agent.call("applications"):
        try:
            _sync_application(agent, item)
            ok = True
        except Exception:
            # 回执不发送异常原文，避免泄露本机文件路径和配置值。
            ok = False
        agent.call("applications/report", sha=item["sha"], profile=item["profile"], ok=ok)
