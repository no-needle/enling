# -*- coding: utf-8 -*-
"""云码（jfbym.com）连接配置：只从环境变量读 token，禁止写进仓库。

环境变量
--------
- ``JFBYM_TOKEN``：用户中心密钥（必填才能发识别请求）
- ``JFBYM_API_BASE``：可选，默认 ``http://api.jfbym.com``
- ``JFBYM_TIMEOUT_SEC``：HTTP 超时秒数，默认 ``20``

知识点
------
- 官方文档：https://www.jfbym.com/demo.html
- 识别走 ``/api/YmServer/customApi``；余额走 ``getUserInfoApi``
"""

from __future__ import annotations

# os：读 JFBYM_*。
import os

# typing：配置字典。
from typing import Any

DEFAULT_API_BASE = "http://api.jfbym.com"


class JfbymConfigError(ValueError):
    """缺少云码配置。"""


def load_jfbym_config(
    *,
    token: str | None = None,
    api_base: str | None = None,
    timeout_sec: float | None = None,
) -> dict[str, Any]:
    """组装客户端配置。显式参数优先于环境变量。

    ``token`` 允许为空字符串时仍返回配置（用于「未配置则跳过」场景）；
    真正发请求前由 ``JfbymClient`` 再校验。
    """
    tok = (token if token is not None else os.getenv("JFBYM_TOKEN", "")).strip()
    base = (
        api_base
        if api_base is not None
        else (os.getenv("JFBYM_API_BASE") or DEFAULT_API_BASE)
    ).strip().rstrip("/") or DEFAULT_API_BASE

    timeout_raw = (
        timeout_sec
        if timeout_sec is not None
        else os.getenv("JFBYM_TIMEOUT_SEC", "20")
    )
    try:
        timeout = float(timeout_raw)
    except (TypeError, ValueError) as exc:
        raise JfbymConfigError(f"JFBYM_TIMEOUT_SEC 无效: {timeout_raw!r}") from exc
    if timeout <= 0:
        raise JfbymConfigError("JFBYM_TIMEOUT_SEC 必须为正数")

    return {
        "token": tok,
        "api_base": base,
        "timeout_sec": timeout,
    }


def require_token(cfg: dict[str, Any] | None = None) -> str:
    """取出非空 token；否则抛 ``JfbymConfigError``。"""
    data = cfg if cfg is not None else load_jfbym_config()
    tok = str(data.get("token") or "").strip()
    if not tok:
        raise JfbymConfigError(
            "缺少云码 token。请在当前应用的 .env 设置 JFBYM_TOKEN（用户中心密钥）。"
        )
    return tok
