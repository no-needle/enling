# -*- coding: utf-8 -*-
"""TEMP: 队列模式设置 API 单测（渠道队列退役后可删本文件）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from taskhub_server.app.main import create_app


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TASKHUB_TOKEN", "gateway-secret")
    monkeypatch.delenv("GATEWAY_TOKEN", raising=False)
    monkeypatch.setenv("TASKHUB_SEED", "0")
    monkeypatch.setenv("TASKHUB_JWT_SECRET", "test-jwt-secret-32bytes-minimum!!")
    monkeypatch.setenv("TASKHUB_ADMIN_USER", "admin")
    monkeypatch.setenv("TASKHUB_ADMIN_PASSWORD", "admin123")
    app = create_app(db_path=tmp_path / "hub-qm.db")
    with TestClient(app) as c:
        yield c


def _admin_headers(client: TestClient) -> dict[str, str]:
    r = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": "admin123"},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_default_queue_mode_is_dispatch(client: TestClient):
    h = _admin_headers(client)
    r = client.get("/api/admin/settings/queue-mode", headers=h)
    assert r.status_code == 200
    assert r.json()["mode"] == "dispatch"


def test_put_product_requires_channel_shop(client: TestClient):
    h = _admin_headers(client)
    bad = client.put(
        "/api/admin/settings/queue-mode",
        headers=h,
        json={"mode": "product", "product_channel": "", "product_shop": ""},
    )
    assert bad.status_code == 400

    ok = client.put(
        "/api/admin/settings/queue-mode",
        headers=h,
        json={
            "mode": "product",
            "product_channel": "抖音",
            "product_shop": "示例店",
        },
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["mode"] == "product"
    assert body["product_channel"] == "抖音"
    assert body["product_shop"] == "示例店"


def test_worker_queue_mode_requires_token(client: TestClient):
    denied = client.get("/api/worker/queue-mode")
    assert denied.status_code == 401

    h = _admin_headers(client)
    client.put(
        "/api/admin/settings/queue-mode",
        headers=h,
        json={
            "mode": "product",
            "product_channel": "抖音",
            "product_shop": "店A",
        },
    )
    got = client.get(
        "/api/worker/queue-mode",
        headers={"X-Auth-Token": "gateway-secret"},
    )
    assert got.status_code == 200
    assert got.json()["mode"] == "product"
    assert got.json()["product_shop"] == "店A"


def test_invalid_mode_rejected(client: TestClient):
    h = _admin_headers(client)
    r = client.put(
        "/api/admin/settings/queue-mode",
        headers=h,
        json={"mode": "both"},
    )
    assert r.status_code == 400
