# -*- coding: utf-8 -*-
"""查看本机 ``taskhub_core.runlog`` 落盘日志（只读）。

目录约定：``logs/{app_name}/{时间}_{pid}.log``。
路径限制在日志根下，禁止 ``..`` 穿越。
"""

from __future__ import annotations

# re：安全文件名。
import re

# time：mtime 展示。
import time

# Path：
from pathlib import Path

# typing：
from typing import Any

from .server_log import _redact_log_text

_SAFE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def _root() -> Path:
    from taskhub_core.runlog import log_root

    return log_root()


def list_log_apps() -> list[str]:
    base = _root()
    if not base.is_dir():
        return []
    names = []
    for p in sorted(base.iterdir()):
        if p.is_dir() and _SAFE.match(p.name):
            names.append(p.name)
    return names


def list_log_files(app: str, *, limit: int = 100) -> list[dict[str, Any]]:
    name = (app or "").strip()
    if not _SAFE.match(name):
        raise ValueError("非法 app 名")
    folder = _root() / name
    if not folder.is_dir():
        return []
    files = sorted(
        folder.glob("*.log"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[: max(1, int(limit))]
    out = []
    for p in files:
        st = p.stat()
        out.append(
            {
                "name": p.name,
                "app": name,
                "size": st.st_size,
                "mtime": time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime(st.st_mtime)
                ),
            }
        )
    return out


def read_log_file(
    app: str,
    file_name: str,
    *,
    max_bytes: int = 256_000,
    tail_lines: int | None = 500,
) -> dict[str, Any]:
    """读日志；默认取末尾若干行，且总量不超过 max_bytes。"""
    name = (app or "").strip()
    fname = (file_name or "").strip()
    if not _SAFE.match(name) or not _SAFE.match(fname) or not fname.endswith(".log"):
        raise ValueError("非法路径")
    root = _root().resolve()
    path = (root / name / fname).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("禁止越权读文件") from exc
    if not path.is_file():
        raise FileNotFoundError(fname)

    # 从文件末尾读固定大小，避免查看正在增长的日志时读取整个文件。
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        truncated = size > max_bytes
        stream.seek(max(0, size - max_bytes))
        data = stream.read(max_bytes)
    text = _redact_log_text(data.decode("utf-8", errors="replace"))
    if truncated and "\n" in text:
        text = text.split("\n", 1)[-1]
    lines = text.splitlines()
    if tail_lines is not None and tail_lines > 0 and len(lines) > tail_lines:
        lines = lines[-int(tail_lines) :]
        truncated = True
    return {
        "app": name,
        "name": fname,
        "truncated": truncated,
        "line_count": len(lines),
        "content": "\n".join(lines),
    }
