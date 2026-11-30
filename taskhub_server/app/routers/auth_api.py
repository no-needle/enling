# -*- coding: utf-8 -*-
"""登录 / 当前用户。

不提供公开注册：账号只能由具备 ``user:admin`` 的管理员在 IAM 接口创建。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .. import iam
from ..auth import require_admin
from ..security import create_access_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


@router.post("/login")
def login(request: Request, body: LoginBody):
    db = request.app.state.db
    with db.lock:
        user = iam.authenticate(db.conn, body.username, body.password)
        db.conn.commit()
    if not user:
        raise HTTPException(401, "用户名或密码错误")
    token = create_access_token(
        user_id=int(user["id"]),
        username=str(user["username"]),
        permissions=list(user.get("permissions") or []),
    )
    return {"access_token": token, "token_type": "bearer", "user": user}


@router.get("/me")
def me(principal: dict = Depends(require_admin)):
    return {"user": principal}


@router.api_route("/register", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
def register_disabled():
    """明确关闭自助注册，避免客户端误调。"""
    raise HTTPException(
        status_code=403,
        detail="已关闭自助注册；请联系管理员在「用户管理」中创建账号",
    )
