# -*- coding: utf-8 -*-
"""密码哈希与 JWT：管理端登录用，Worker 仍走 X-Auth-Token。

知识点
------
- 密码：标准库 ``hashlib.pbkdf2_hmac``，不引入 bcrypt 编译依赖
- JWT：``PyJWT``，HS256；密钥 ``TASKHUB_JWT_SECRET``（缺省开发密钥）
"""

from __future__ import annotations

# base64：盐与派生密钥编码。
import base64

# hashlib / hmac / secrets：口令派生与安全随机。
import hashlib
import hmac
import os
import secrets

# time：JWT 过期。
import time

# typing：
from typing import Any

# jwt：签发/校验管理端 access_token。
import jwt

_JWT_ALG = "HS256"
_PBKDF2_ROUNDS = 120_000


def jwt_secret() -> str:
    raw = (os.getenv("TASKHUB_JWT_SECRET") or "").strip()
    if raw:
        return raw
    # 开发默认；生产务必设置 TASKHUB_JWT_SECRET
    return "taskhub-dev-jwt-secret-change-me"


def jwt_expire_sec() -> int:
    raw = (os.getenv("TASKHUB_JWT_EXPIRE_SEC") or "").strip()
    if not raw:
        return 86400 * 7
    try:
        return max(300, int(float(raw)))
    except ValueError:
        return 86400 * 7


def hash_password(password: str) -> str:
    """返回 ``pbkdf2$iterations$salt_b64$hash_b64``。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        (password or "").encode("utf-8"),
        salt,
        _PBKDF2_ROUNDS,
    )
    return "pbkdf2${}${}${}".format(
        _PBKDF2_ROUNDS,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, rounds_s, salt_b64, hash_b64 = (stored or "").split("$", 3)
        if kind != "pbkdf2":
            return False
        rounds = int(rounds_s)
        salt = base64.urlsafe_b64decode(salt_b64.encode("ascii"))
        expect = base64.urlsafe_b64decode(hash_b64.encode("ascii"))
        got = hashlib.pbkdf2_hmac(
            "sha256",
            (password or "").encode("utf-8"),
            salt,
            rounds,
        )
        return hmac.compare_digest(got, expect)
    except Exception:  # noqa: BLE001
        return False


def create_access_token(
    *,
    user_id: int,
    username: str,
    permissions: list[str],
) -> str:
    now = int(time.time())
    payload = {
        "sub": str(user_id),
        "username": username,
        "perms": list(permissions),
        "iat": now,
        "exp": now + jwt_expire_sec(),
        "typ": "access",
    }
    return jwt.encode(payload, jwt_secret(), algorithm=_JWT_ALG)


def decode_access_token(token: str) -> dict[str, Any]:
    raw = (token or "").strip()
    if not raw:
        raise jwt.InvalidTokenError("empty token")
    data = jwt.decode(raw, jwt_secret(), algorithms=[_JWT_ALG])
    if data.get("typ") != "access":
        raise jwt.InvalidTokenError("not access token")
    return data
