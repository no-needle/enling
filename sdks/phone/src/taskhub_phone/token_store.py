# -*- coding: utf-8 -*-
"""蜂鸟 JWT 本地落盘（gitignore），避免每次手工改 ``.env``。

优先级（由 ``resolve_token`` / ``load_fnyunhao_config`` 使用）
----------------------------------------------------------
1. 显式传入
2. 环境变量 ``FNYUNHAO_TOKEN``
3. 本文件旁 ``.fnyunhao_token``（JSON：``{"token": "..."}``）

禁止把真实 token 提交进仓库；日志只用 ``mask_token``。
"""

from __future__ import annotations

# json：读写落盘结构。
import json

# os：读环境变量。
import os

# Path：定位包内 token 文件。
from pathlib import Path

# datetime：记录更新时间（仅供人读，不做硬过期）。
from datetime import datetime

from .config import mask_token

__all__ = [
    "DEFAULT_TOKEN_PATH",
    "read_token_file",
    "write_token_file",
    "resolve_token",
]

# 本机状态跟随设备数据目录，避免安装包升级后读不到原有配置。
from taskhub_core.envload import repo_root

DEFAULT_TOKEN_PATH = repo_root() / "common" / "fnyunhao" / ".fnyunhao_token"


def read_token_file(path: Path | None = None) -> str:
    """读本地 JWT；文件不存在或损坏返回空串。"""
    target = path or DEFAULT_TOKEN_PATH
    if not target.is_file():
        return ""
    try:
        text = target.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not text:
        return ""
    # 兼容纯文本单行 JWT
    if not text.startswith("{"):
        return text.splitlines()[0].strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if isinstance(data, dict):
        return str(data.get("token") or "").strip()
    return ""


def write_token_file(token: str, path: Path | None = None) -> Path:
    """写入本地 JWT（JSON）。返回实际路径。"""
    tok = (token or "").strip()
    if not tok:
        raise ValueError("不能写入空 token")
    target = path or DEFAULT_TOKEN_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "token": tok,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "token_masked": mask_token(tok),
    }
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


def resolve_token(*, explicit: str | None = None) -> str:
    """显式 → ``FNYUNHAO_TOKEN`` → 本地文件。"""
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    env = (os.getenv("FNYUNHAO_TOKEN") or "").strip()
    if env:
        return env
    return read_token_file()
