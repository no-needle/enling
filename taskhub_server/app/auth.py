# -*- coding: utf-8 -*-
"""简易鉴权：请求头 ``X-Auth-Token`` 对齐 TaskHubClient。

若环境变量 ``TASKHUB_TOKEN`` / ``GATEWAY_TOKEN`` 为空，则开发态不校验（便于本地看效果）。
配置了 token 时：头缺失或不匹配 → 401。
"""

from __future__ import annotations

# os：读 token。
import os

# fastapi：依赖注入与 HTTPException。
from fastapi import Header, HTTPException, status


def resolve_expected_token() -> str:
    return (
        (os.getenv("TASKHUB_TOKEN") or "").strip()
        or (os.getenv("GATEWAY_TOKEN") or "").strip()
    )


async def require_token(
    x_auth_token: str | None = Header(default=None, alias="X-Auth-Token"),
) -> None:
    """FastAPI 依赖：可选强制 token。"""
    expected = resolve_expected_token()
    if not expected:
        return
    got = (x_auth_token or "").strip()
    if got != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or missing X-Auth-Token",
        )
