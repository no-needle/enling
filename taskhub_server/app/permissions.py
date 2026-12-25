# -*- coding: utf-8 -*-
"""权限码目录：前后端共用字符串，按配置绑定到角色。"""

from __future__ import annotations

# 权限码 → 中文说明（管理页勾选）
# 约定：无公开注册；用户仅能由具备 user:admin 的管理员添加
PERMISSION_CATALOG: dict[str, str] = {
    "dashboard:read": "查看总览",
    "dispatch:read": "查看任务",
    "dispatch:write": "操作任务（创建/暂停/立即执行等）",
    "product:read": "查看渠道队列",
    "product:write": "操作渠道队列",
    "device:read": "查看设备",
    "device:write": "管理设备",
    "shop:read": "查看业务账号组",
    "shop:write": "管理业务账号组和渠道",
    "app:read": "查看应用",
    "app:write": "管理应用",
    "log:read": "查看运行日志",
    "user:admin": "用户管理（添加/编辑/删除账号，禁止自助注册）",
    "role:admin": "角色与权限配置",
}

ALL_PERMISSIONS: tuple[str, ...] = tuple(PERMISSION_CATALOG.keys())

# 预置角色
ROLE_ADMIN = "admin"
ROLE_OPERATOR = "operator"
ROLE_VIEWER = "viewer"

# 运维：业务操作，不含用户/角色管理（不能自行开户）
OPERATOR_PERMS: tuple[str, ...] = (
    "dashboard:read",
    "dispatch:read",
    "dispatch:write",
    "product:read",
    "product:write",
    "device:read",
    "device:write",
    "shop:read",
    "shop:write",
    "app:read",
    "app:write",
    "log:read",
)

# 只读：无写权限、无 IAM
VIEWER_PERMS: tuple[str, ...] = (
    "dashboard:read",
    "dispatch:read",
    "product:read",
    "device:read",
    "shop:read",
    "app:read",
    "log:read",
)
