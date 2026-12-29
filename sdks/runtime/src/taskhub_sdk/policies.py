"""只解析本地应用清单。试跑只接受关闭写入的固定开关，就绪检查只返回布尔值。

不执行应用自定义表达式，也不把设备上的配置写入常驻进程或心跳。
"""

import json  # 读取选定版本的清单，避免从调度参数注入策略。
import os  # 使用进程环境的副本，不修改其他任务的环境。
from . import _workspace_root
from pathlib import Path  # 定位源码工程，约束配置文件不得跨出设备根目录。


import re  # 限制声明中的环境变量和配置目录名称。

from taskhub_core.envload import repo_root
from .runtime import _valid
from .legacy import _OLD_TRIAL, _OLD_READY, _signed


def _manifest(job, release):
    """由调用方固定运行版本，禁止选完策略后再读取一次安装指针。"""
    if not _valid(job, "0.0.0"):
        raise ValueError("无效的任务名")
    if _signed(job):
        return {"app_id": job}
    base = release or _workspace_root() / "applications" / job
    file = base / "app.json"
    if release is None and not file.exists():
        return {"app_id": job}  # 旧版只有本地注册回调的任务。
    data = json.loads(file.read_text("utf8"))
    if not isinstance(data, dict) or data.get("app_id") != job:
        raise ValueError("应用清单与任务名不符")
    # 来源由本机版本选择决定，不接受清单或调度消息指定任意配置路径。
    data["_installed"] = release is not None
    return data


def _trial(config):
    """既有平台要求原有的全部保护开关。新应用必须明确支持一种安全的试跑协议。"""
    old = _OLD_TRIAL.get(config["app_id"])
    flags = config.get("trial", old)
    if flags is None and "trial" not in config:
        return None
    allowed = {"do_submit": False, "dry_run": True, "submit_mode": "warehouse_draft"}
    if (not isinstance(flags, dict) or not flags or (old and flags != old)
            or any(key not in allowed or type(value) is not type(allowed[key]) or value != allowed[key]
                   for key, value in flags.items())):
        raise ValueError("试跑声明缺少保护开关或包含未允许的参数")
    # 新任务默认只执行一次，队列循环仅保留给已使用旧快捷参数的应用。
    return {**({} if old else {"mode": "once"}), **flags,
            "do_submit": False, "write_db": False, "update_feishu": False}


def _readiness(config):
    """先检查必填项，再按顺序选择首个已启用的配置组，不能跨账号拼接字段。"""
    spec = config.get("readiness", _OLD_READY.get(config["app_id"]))
    if spec is None and "readiness" not in config:
        return None
    old = _OLD_READY.get(config["app_id"])
    if old and spec != old:
        # 升级中的老网关仍信任原有布尔标记，不能通过删减必填项使旧任务误报就绪。
        raise ValueError("不能更改旧版设备所需的就绪条件")

    def valid_keys(keys):
        return isinstance(keys, list) and all(isinstance(k, str) and re.fullmatch(r"[A-Z_][A-Z0-9_]*", k) for k in keys)

    def valid_package(name):
        return isinstance(name, str) and re.fullmatch(r"(?:config/)?[A-Za-z0-9_-]+", name)

    if (not isinstance(spec, dict) or set(spec) - {"required", "packages", "alternatives"}
            or not valid_keys(spec.get("required", [])) or not isinstance(spec.get("packages", []), list)
            or not all(valid_package(name) for name in spec.get("packages", []))
            or not isinstance(spec.get("alternatives", []), list)
            or not (spec.get("required") or spec.get("alternatives"))):
        raise ValueError("无效的应用就绪声明")
    for group in spec.get("alternatives", []):
        if (not isinstance(group, dict) or set(group) - {"package", "required", "detect"}
                or not group.get("required") or not valid_keys(group["required"])
                or not valid_keys(group.get("detect", []))
                or ("package" in group and not valid_package(group["package"]))):
            raise ValueError("无效的就绪候选配置")
    return spec


def _ready(config, packages=()):
    """配置损坏只暂停该应用。凭据不参与日志或跨进程传输。"""
    try:
        spec = _readiness(config)
        if not spec:
            return True
        root = repo_root().resolve()
        from taskhub_core.envload import _app_dir, _app_values
        if "entrypoint" in config:
            installed = config.get("_installed", True)
            base = _app_dir(root if installed else _workspace_root(), config["app_id"], installed=installed)
            if config.get("_installed", True):
                from taskhub_core.envload import _bound_base
                base = _bound_base(base, config["version"])
            env, _ = _app_values(base, config)

        else:
            # 历史布尔探针只检查已注入的变量，不再根据参数读取磁盘。
            env = dict(os.environ)
        if not all((env.get(k) or "").strip() for k in spec.get("required", [])):
            return False
        groups = spec.get("alternatives", [])
        for group in groups:
            required = set(group["required"])
            present = {k for k in required.union(group.get("detect", [])) if (env.get(k) or "").strip()}
            if present:
                return required <= present
        return not groups
    except (OSError, ValueError, RuntimeError):
        return False
