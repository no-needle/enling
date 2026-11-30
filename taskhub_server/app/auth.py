# -*- coding: utf-8 -*-
"""鉴权：Worker 用 ``X-Auth-Token``；管理端可用 JWT Bearer 或兼容网关 token。

知识点
------
- ``require_token``：调度/心跳/旧客户端，只认环境变量网关口令
- ``require_admin``：管理 API，接受 Bearer JWT 或 X-Auth-Token（超管旁路）
- ``require_perm("dispatch:write")``：校验 JWT 权限；网关 token / 开发态视为全权限
"""

from __future__ import annotations

# os：读 token。
import os

# typing：
from typing import Any, Callable

# fastapi：
from fastapi import Depends, Header, HTTPException, Request, status

from . import iam
from .permissions import ALL_PERMISSIONS
from .security import decode_access_token


def resolve_expected_token() -> str:
    return (
        (os.getenv("TASKHUB_TOKEN") or "").strip()
        or (os.getenv("GATEWAY_TOKEN") or "").strip()
    )


async def require_token(
    x_auth_token: str | None = Header(default=None, alias="X-Auth-Token"),
) -> None:
    """Worker / 队列接口：可选强制网关 token。"""
    expected = resolve_expected_token()
    if not expected:
        return
    got = (x_auth_token or "").strip()
    if got != expected:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or missing X-Auth-Token",
        )


def _extract_bearer(authorization: str | None) -> str:
    raw = (authorization or "").strip()
    if not raw:
        return ""
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _full_principal(auth_type: str, username: str) -> dict[str, Any]:
    return {
        "auth_type": auth_type,
        "user_id": 0,
        "username": username,
        "permissions": list(ALL_PERMISSIONS),
        "roles": ["admin"],
    }


async def require_admin(
    request: Request,
    authorization: str | None = Header(default=None),
    x_auth_token: str | None = Header(default=None, alias="X-Auth-Token"),
) -> dict[str, Any]:
    """管理端：JWT 用户 或 网关 token（全权限旁路）。"""
    expected = resolve_expected_token()
    gateway = (x_auth_token or "").strip()
    if expected and gateway and gateway == expected:
        return _full_principal("gateway", "gateway")

    token = _extract_bearer(authorization)
    if not token and gateway:
        # 允许把 JWT 误放在 X-Auth-Token（便于过渡）
        token = gateway

    if not token:
        if expected:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="需要登录（Authorization: Bearer <jwt>）或有效 X-Auth-Token",
            )
        # 未配置网关口令：开发态虚拟超管
        return _full_principal("dev", "dev")

    # 若 token 恰好等于网关口令
    if expected and token == expected:
        return _full_principal("gateway", "gateway")

    try:
        payload = decode_access_token(token)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"invalid jwt: {exc}",
        ) from exc

    uid = int(payload.get("sub") or 0)
    db = request.app.state.db
    with db.lock:
        user = iam.get_user_by_id(db.conn, uid)
        if not user or not user.get("enabled"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="user disabled or missing",
            )
        perms = iam.user_permissions(db.conn, uid)
        roles = iam.user_roles(db.conn, uid)

    return {
        "auth_type": "jwt",
        "user_id": uid,
        "username": str(payload.get("username") or user.get("username") or ""),
        "permissions": perms,
        "roles": roles,
    }


def _is_super_admin(principal: dict[str, Any]) -> bool:
    if principal.get("auth_type") in ("gateway", "dev"):
        return True
    have = set(principal.get("permissions") or [])
    return "user:admin" in have and "role:admin" in have


def require_perm(*need: str) -> Callable[..., Any]:
    """要求具备全部 listed 权限（AND）。gateway/dev 旁路。"""

    async def _dep(
        principal: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        if _is_super_admin(principal):
            return principal
        have = set(principal.get("permissions") or [])
        missing = [p for p in need if p not in have]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"缺少权限: {', '.join(missing)}",
            )
        return principal

    return _dep


def require_any_perm(*need: str) -> Callable[..., Any]:
    """要求具备 listed 权限之一（OR）。gateway/dev 旁路。"""

    async def _dep(
        principal: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        if _is_super_admin(principal):
            return principal
        have = set(principal.get("permissions") or [])
        if any(p in have for p in need):
            return principal
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"缺少权限（需其一）: {', '.join(need)}",
        )

    return _dep
