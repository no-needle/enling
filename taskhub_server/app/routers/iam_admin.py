# -*- coding: utf-8 -*-
"""用户 / 角色 / 权限管理 API。

用户添加仅管理员（``user:admin``）；无公开注册入口。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import iam
from ..auth import require_any_perm, require_perm
from ..permissions import ROLE_ADMIN

router = APIRouter(prefix="/api/admin/iam", tags=["iam"])


class CreateUserBody(BaseModel):
    username: str
    password: str
    display_name: str = ""
    role_keys: list[str] = Field(default_factory=lambda: ["viewer"])
    enabled: bool = True


class UpdateUserBody(BaseModel):
    display_name: str | None = None
    password: str | None = None
    role_keys: list[str] | None = None
    enabled: bool | None = None


class UpdateRoleBody(BaseModel):
    permissions: list[str]


def _caller_is_admin_role(principal: dict[str, Any]) -> bool:
    if principal.get("auth_type") in ("gateway", "dev"):
        return True
    roles = set(principal.get("roles") or [])
    if ROLE_ADMIN in roles:
        return True
    # 同时具备用户+角色管理权视为超管
    perms = set(principal.get("permissions") or [])
    return "user:admin" in perms and "role:admin" in perms


def _assert_can_assign_roles(principal: dict[str, Any], role_keys: list[str]) -> None:
    """非 admin 角色调用方不可把别人设为 admin。"""
    keys = [(k or "").strip() for k in role_keys if (k or "").strip()]
    if ROLE_ADMIN not in keys:
        return
    if not _caller_is_admin_role(principal):
        raise HTTPException(403, "仅管理员可将用户设为 admin 角色")


@router.get("/permissions", dependencies=[Depends(require_perm("role:admin"))])
def list_permission_codes():
    return {"items": iam.list_permissions_catalog()}


@router.get(
    "/roles",
    dependencies=[Depends(require_any_perm("role:admin", "user:admin"))],
)
def list_roles(request: Request):
    """角色列表：角色管理员可改配置；用户管理员创建账号时需选角色。"""
    db = request.app.state.db
    with db.lock:
        items = iam.list_roles(db.conn)
    return {"items": items}


@router.put("/roles/{role_key}", dependencies=[Depends(require_perm("role:admin"))])
def update_role(request: Request, role_key: str, body: UpdateRoleBody):
    db = request.app.state.db
    with db.lock:
        row = iam.update_role_permissions(db.conn, role_key, body.permissions)
        db.conn.commit()
    if not row:
        raise HTTPException(404, "role not found")
    return row


@router.get("/users", dependencies=[Depends(require_perm("user:admin"))])
def list_users(request: Request):
    db = request.app.state.db
    with db.lock:
        items = iam.list_users(db.conn)
    return {"items": items}


@router.post("/users")
def create_user(
    request: Request,
    body: CreateUserBody,
    principal: dict = Depends(require_perm("user:admin")),
):
    """仅管理员可添加用户（无自助注册）。"""
    _assert_can_assign_roles(principal, body.role_keys)
    db = request.app.state.db
    with db.lock:
        try:
            row = iam.create_user(
                db.conn,
                username=body.username,
                password=body.password,
                display_name=body.display_name,
                role_keys=body.role_keys,
                enabled=body.enabled,
            )
            db.conn.commit()
        except ValueError as exc:
            db.conn.rollback()
            raise HTTPException(400, str(exc)) from exc
    return row


@router.put("/users/{user_id}")
def update_user(
    request: Request,
    user_id: int,
    body: UpdateUserBody,
    principal: dict = Depends(require_perm("user:admin")),
):
    if body.role_keys is not None:
        _assert_can_assign_roles(principal, body.role_keys)
    db = request.app.state.db
    with db.lock:
        try:
            iam.ensure_not_demote_last_admin(
                db.conn,
                user_id,
                role_keys=body.role_keys,
                enabled=body.enabled,
            )
            row = iam.update_user(
                db.conn,
                user_id,
                display_name=body.display_name,
                password=body.password,
                role_keys=body.role_keys,
                enabled=body.enabled,
            )
            db.conn.commit()
        except ValueError as exc:
            db.conn.rollback()
            raise HTTPException(400, str(exc)) from exc
    if not row:
        raise HTTPException(404, "user not found")
    return row


@router.delete("/users/{user_id}")
def delete_user(
    request: Request,
    user_id: int,
    principal: dict = Depends(require_perm("user:admin")),
):
    # 禁止删自己（JWT）；网关旁路仍受「最后管理员」约束
    if principal.get("auth_type") == "jwt" and int(principal.get("user_id") or 0) == int(
        user_id
    ):
        raise HTTPException(400, "不能删除当前登录账号")
    db = request.app.state.db
    with db.lock:
        try:
            ok = iam.delete_user(db.conn, user_id)
            db.conn.commit()
        except ValueError as exc:
            db.conn.rollback()
            raise HTTPException(400, str(exc)) from exc
    if not ok:
        raise HTTPException(404, "user not found")
    return {"ok": True, "user_id": user_id}
