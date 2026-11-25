# -*- coding: utf-8 -*-
"""单文件任务入参：一个 JSON 包含 job + 全部运行参数。

格式（推荐）
----------
::

    {
      "job": "doudian_publish",
      "payload": {
        "task_params": { "...": "完整当前商品" },
        "do_submit": false
      },
      "env_packages": ["doudian"]
    }

``cdp_url`` 可省略（``CHROME_CDP`` / 默认 ``127.0.0.1:9222``）。

扁平写法（无 payload 键时，除保留字段外全部进 payload）::

    {
      "job": "doudian_publish",
      "task_params": { "...": "完整当前商品" },
      "do_submit": false
    }

一键运行::

    python -m apps path/to/job.json
"""

from __future__ import annotations

# json：读任务文件。
import json

# Path：任务文件路径。
from pathlib import Path

# typing：解析结果。
from typing import Any

# 顶层保留字段，不进入 payload（扁平写法时）
_RESERVED = frozenset({"job", "payload", "env_packages", "packages"})


class JobFileError(ValueError):
    """任务 JSON 无效。"""


def load_job_file(path: str | Path) -> dict[str, Any]:
    """读取并校验任务文件，返回 ``{job, payload, env_packages}``。"""
    file_path = Path(path)
    if not file_path.is_file():
        raise JobFileError(f"任务文件不存在: {file_path}")
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise JobFileError(f"无法解析任务 JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise JobFileError("任务文件根节点必须是 JSON 对象")

    job = str(raw.get("job") or "").strip()
    if not job:
        raise JobFileError("任务文件缺少 job 字段")

    if "payload" in raw:
        payload = raw.get("payload")
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise JobFileError("payload 必须是对象")
    else:
        payload = {k: v for k, v in raw.items() if k not in _RESERVED}

    env_packages: list[str] = []
    for key in ("env_packages", "packages"):
        val = raw.get(key)
        if val is None:
            continue
        if isinstance(val, str) and val.strip():
            env_packages = [val.strip()]
        elif isinstance(val, list):
            env_packages = [str(x).strip() for x in val if str(x).strip()]
        else:
            raise JobFileError(f"{key} 须为字符串或字符串列表")
        break

    return {
        "job": job,
        "payload": dict(payload),
        "env_packages": env_packages,
        "path": str(file_path.resolve()),
    }
