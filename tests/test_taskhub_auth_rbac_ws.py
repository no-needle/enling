# -*- coding: utf-8 -*-
"""JWT 登录、RBAC 权限、任务 WebSocket 冒烟。"""

from __future__ import annotations

# pathlib：临时库。
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskhub_server.app.main import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # 强制走 JWT：配置网关口令后管理 API 不再开发旁路
    monkeypatch.setenv("TASKHUB_TOKEN", "gateway-secret")
    monkeypatch.delenv("GATEWAY_TOKEN", raising=False)
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_JWT_SECRET", "test-jwt-secret-32bytes-minimum!!")
    monkeypatch.setenv("TASKHUB_ADMIN_USER", "admin")
    monkeypatch.setenv("TASKHUB_ADMIN_PASSWORD", "admin123")
    db = tmp_path / "hub-auth.db"
    app = create_app(db_path=db)
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, user="admin", password="admin123") -> str:
    r = client.post("/api/auth/login", json={"username": user, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_login_and_me(client: TestClient):
    bad = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401

    token = _login(client)
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    body = me.json()["user"]
    assert body["username"] == "admin"
    assert "dispatch:write" in body["permissions"]
    assert "user:admin" in body["permissions"]


def test_admin_requires_auth(client: TestClient):
    r = client.get("/api/admin/stats")
    assert r.status_code == 401


def test_gateway_token_bypass(client: TestClient):
    r = client.get(
        "/api/admin/stats",
        headers={"X-Auth-Token": "gateway-secret"},
    )
    assert r.status_code == 200


def test_viewer_cannot_write_dispatch(client: TestClient):
    admin = _login(client)
    # 创建只读用户
    created = client.post(
        "/api/admin/iam/users",
        headers={"Authorization": f"Bearer {admin}"},
        json={
            "username": "viewer1",
            "password": "pass1234",
            "role_keys": ["viewer"],
            "enabled": True,
        },
    )
    assert created.status_code == 200, created.text

    vtoken = _login(client, "viewer1", "pass1234")
    # 可读
    listed = client.get(
        "/api/admin/dispatch-tasks",
        headers={"Authorization": f"Bearer {vtoken}"},
    )
    assert listed.status_code == 200

    # 不可写
    denied = client.post(
        "/api/admin/dispatch-tasks",
        headers={"Authorization": f"Bearer {vtoken}"},
        json={
            "job": "doudian_publish",
            "payload": {"mode": "once"},
            "schedule_type": "immediate",
        },
    )
    assert denied.status_code == 403


def test_role_permission_config(client: TestClient):
    admin = _login(client)
    # 把 viewer 角色去掉 dispatch:read
    roles = client.get(
        "/api/admin/iam/roles",
        headers={"Authorization": f"Bearer {admin}"},
    )
    assert roles.status_code == 200
    viewer = next(x for x in roles.json()["items"] if x["role_key"] == "viewer")
    new_perms = [p for p in viewer["permissions"] if p != "dispatch:read"]
    upd = client.put(
        "/api/admin/iam/roles/viewer",
        headers={"Authorization": f"Bearer {admin}"},
        json={"permissions": new_perms},
    )
    assert upd.status_code == 200
    assert "dispatch:read" not in upd.json()["permissions"]


def test_register_disabled(client: TestClient):
    r = client.post("/api/auth/register", json={"username": "x", "password": "y"})
    assert r.status_code == 403
    assert "注册" in (r.json().get("detail") or "")


def test_non_admin_cannot_create_user(client: TestClient):
    admin = _login(client)
    op = client.post(
        "/api/admin/iam/users",
        headers={"Authorization": f"Bearer {admin}"},
        json={
            "username": "ops1",
            "password": "pass1234",
            "role_keys": ["operator"],
            "enabled": True,
        },
    )
    assert op.status_code == 200, op.text
    token = _login(client, "ops1", "pass1234")
    denied = client.post(
        "/api/admin/iam/users",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "username": "hacker",
            "password": "pass1234",
            "role_keys": ["viewer"],
        },
    )
    assert denied.status_code == 403


def test_cannot_delete_last_admin(client: TestClient):
    admin = _login(client)
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {admin}"})
    uid = me.json()["user"]["user_id"]
    r = client.delete(
        f"/api/admin/iam/users/{uid}",
        headers={"Authorization": f"Bearer {admin}"},
    )
    # 删自己或最后管理员都会被拒
    assert r.status_code == 400


def test_websocket_task_update(client: TestClient):
    token = _login(client)
    with client.websocket_connect(f"/api/ws?token={token}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"

        created = client.post(
            "/api/admin/dispatch-tasks",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "job": "doudian_publish",
                "payload": {"mode": "once"},
                "schedule_type": "immediate",
                "priority": 1,
            },
        )
        assert created.status_code == 200, created.text
        tid = created.json()["task_id"]

        # 可能先收到 pong 以外的业务事件；最多读几条
        saw = False
        for _ in range(5):
            msg = ws.receive_json()
            if msg.get("type") == "task_updated" and (
                msg.get("task_id") == tid or (msg.get("task") or {}).get("task_id") == tid
            ):
                saw = True
                break
        assert saw, "未收到 task_updated WebSocket 事件"
