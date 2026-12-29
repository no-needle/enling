"""用隔离 SQLite 和设备替身验证请求互斥、来源隔离、超时和消费保护。"""
import json  # 生成测试专用设备密钥表。
from concurrent.futures import ThreadPoolExecutor  # 让同一设备同时发起两次消费。

import pytest  # 临时目录和替身不会污染企业配置。
from fastapi.testclient import TestClient  # 进程内调用，无外部短信服务。

from taskhub_server.app.main import create_app
from taskhub_server.app.routers import sms

ADMIN = "/api/admin/settings/sms"
START = "/api/worker/sms/requests"
RESULT = "/api/sms/results"
BODY = {"line": "office", "platform": "shop", "scene": "login"}
KEYS = {"box": "x" * 32, "other": "y" * 32}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEYS", json.dumps(KEYS))
    monkeypatch.setenv("TASKHUB_TOKEN", "test-gateway")
    monkeypatch.setenv("TASKHUB_SEED", "0")
    app = create_app(db_path=tmp_path / "test.sqlite")
    with TestClient(app) as cli:
        cli.headers.update({"X-Auth-Token": "test-gateway", "X-Update-Key": KEYS["box"]})
        assert cli.get(ADMIN).status_code == 403
        app.dependency_overrides[sms._server_admin] = lambda: None
        assert cli.post(START + "?device=box", json=BODY).status_code == 403
        key = cli.post(ADMIN + "/rotate").json()["key"]
        assert cli.put(ADMIN, json={"enabled": True, "lines": ["office"]}).status_code == 200
        assert key not in cli.get(ADMIN).text
        yield cli, {"X-Sms-Key": key}


def test_binding_and_atomic_consume(server):
    cli, auth = server
    rid = cli.post(START + "?device=box", json=BODY).json()["request_id"]
    path = START + "/" + rid
    result = dict(BODY, request_id=rid, source="enterprise", outcome="verified")
    assert cli.post(START + "?device=box", json=dict(BODY, platform="another")).status_code == 409
    assert cli.get(path + "?device=other").status_code == 403
    assert cli.get(path + "?device=other", headers={"X-Update-Key": KEYS["other"]}).status_code == 404
    assert cli.post(RESULT, json=result).status_code == 403
    assert cli.post(RESULT, json=dict(result, content="test"), headers=auth).status_code == 422
    for field in ("line", "scene", "source", "platform"):
        assert cli.post(RESULT, json={**result, field: "wrong"}, headers=auth).status_code == 404
    assert cli.get(path + "?device=box").json()["status"] == "pending"
    for _ in range(2):
        assert cli.post(RESULT, json=result, headers=auth).status_code == 200
    with ThreadPoolExecutor(2) as pool:
        codes = pool.map(lambda _: cli.post(path + "/consume?device=box").status_code, range(2))
        assert sorted(codes) == [200, 409]
    assert cli.post(RESULT, json=result, headers=auth).status_code == 409
    assert cli.get(path + "?device=box").json()["status"] == "consumed"


def test_expiry_rotation_and_manual(server, monkeypatch):
    cli, auth = server
    clock = [1000]
    monkeypatch.setattr(sms, "time", lambda: clock[0])
    def begin():
        return cli.post(START + "?device=box", json=BODY).json()["request_id"]

    rid = begin()
    clock[0] += 121
    result = dict(BODY, request_id=rid, source="enterprise", outcome="verified")
    assert cli.post(RESULT, json=result, headers=auth).status_code == 409
    assert cli.get(START + "/" + rid + "?device=box").json()["status"] == "expired"
    rid = begin()
    assert cli.post(RESULT, json=dict(result, request_id=rid, outcome="manual"), headers=auth).is_success
    assert cli.post(START + "/" + rid + "/consume?device=box").status_code == 409
    rid = begin()
    cli.post(ADMIN + "/rotate").raise_for_status()
    assert cli.post(RESULT, json=dict(result, request_id=rid), headers=auth).status_code == 403
    assert cli.get(START + "/" + rid + "?device=box").json()["status"] == "cancelled"
    clock[0] += 4000
    assert cli.get(ADMIN).json()["records"] == []


def test_sdk_to_authorized_channel(server, monkeypatch):
    """只替换网络传输，设备 SDK 的认证头、状态解析和一次性确认均走实际接口。"""
    from taskhub_sms import VerificationClient, SmsCodeError

    cli, auth = server
    monkeypatch.setenv("DEVICE_ID", "box")
    monkeypatch.setenv("TASKHUB_BASE_URL", "https://enterprise.invalid")
    monkeypatch.setenv("TASKHUB_UPDATE_WORKER_KEY", KEYS["box"])

    def transport(method, url, *, headers, params, json, timeout, allow_redirects):
        assert not allow_redirects and timeout > 0
        assert headers["X-Update-Key"] == KEYS["box"]
        return cli.request(method, url.removeprefix("https://enterprise.invalid"), headers=headers,
                           params=params, json=json)

    monkeypatch.setattr("taskhub_sms.client.requests.request", transport)
    device = VerificationClient()
    rid = device.start(**BODY)["request_id"]
    assert device.status(rid)["status"] == "pending"
    result = dict(BODY, source="enterprise", request_id=rid, outcome="verified")
    cli.post(RESULT, headers=auth, json=result).raise_for_status()
    assert device.consume(rid)["status"] == "consumed"
    with pytest.raises(SmsCodeError, match="409"):
        device.consume(rid)


@pytest.mark.parametrize("outcome", ["manual", "denied"])
def test_conflict_blocks_consumption(server, outcome):
    """冲突必须在返回 409 前落库，否则回滚会使旧成功继续可用。"""
    cli, auth = server
    rid = cli.post(START + "?device=box", json=BODY).json()["request_id"]
    result = dict(BODY, request_id=rid, source="enterprise", outcome="verified")
    cli.post(RESULT, headers=auth, json=result).raise_for_status()
    assert cli.post(RESULT, headers=auth, json=dict(result, outcome=outcome)).status_code == 409
    path = START + "/" + rid
    assert cli.get(path + "?device=box").json()["status"] == "conflict"
    assert cli.post(RESULT, headers=auth, json=result).status_code == 409
    assert cli.post(path + "/consume?device=box").status_code == 409
