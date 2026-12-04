"""HTTP 客户端基座（pdd.client）：配置解析、限流退避、Cookie 实时落盘。

全部用 ``responses`` mock，不打外网；Cookie 落盘走临时目录。

重点覆盖 2026-12-02 新增的三件事：
1. 限流识别（``54001`` / 「操作太过频繁」/「网络繁忙」）与退避重试；
2. 网络层异常（SSL EOF / 连接重置）也重试，耗尽后统一抛 ``PddApiError``；
3. 每次请求后 Cookie 变化自动落盘（多账号文件）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import responses

from pdd.client import (
    DEFAULT_API_BASE,
    DEFAULT_MIN_INTERVAL_MS,
    DEFAULT_PERSIST_DEBOUNCE_MS,
    DEFAULT_RETRY_BACKOFF_MS,
    PddApiError,
    PddClient,
    PddRateLimited,
    PddSessionExpiredError,
    _looks_rate_limited,
    resolve_min_interval_ms,
    resolve_persist_debounce_ms,
    resolve_retry_backoff_ms,
)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """隔离环境：会话目录与账号环境变量都清干净。"""
    session_dir = tmp_path / "sessions"
    monkeypatch.setenv("PDD_SESSION_DIR", str(session_dir))
    monkeypatch.delenv("PDD_ACCOUNT", raising=False)
    monkeypatch.delenv("PDD_COOKIE_PERSIST_MS", raising=False)
    monkeypatch.delenv("PDD_RETRY_BACKOFF_MS", raising=False)
    monkeypatch.delenv("PDD_MIN_REQUEST_INTERVAL_MS", raising=False)
    return session_dir


# ───────────────────────────────────────────────────────── 配置解析


def test_resolve_min_interval_ms(monkeypatch: pytest.MonkeyPatch):
    assert resolve_min_interval_ms() == DEFAULT_MIN_INTERVAL_MS
    monkeypatch.setenv("PDD_MIN_REQUEST_INTERVAL_MS", "0")
    assert resolve_min_interval_ms() == 0
    monkeypatch.setenv("PDD_MIN_REQUEST_INTERVAL_MS", "-5")
    assert resolve_min_interval_ms() == 0
    monkeypatch.setenv("PDD_MIN_REQUEST_INTERVAL_MS", "abc")
    assert resolve_min_interval_ms() == DEFAULT_MIN_INTERVAL_MS


def test_resolve_persist_debounce_ms(monkeypatch: pytest.MonkeyPatch):
    assert resolve_persist_debounce_ms() == DEFAULT_PERSIST_DEBOUNCE_MS == 0
    monkeypatch.setenv("PDD_COOKIE_PERSIST_MS", "2000")
    assert resolve_persist_debounce_ms() == 2000
    monkeypatch.setenv("PDD_COOKIE_PERSIST_MS", "x")
    assert resolve_persist_debounce_ms() == DEFAULT_PERSIST_DEBOUNCE_MS


def test_resolve_retry_backoff_ms(monkeypatch: pytest.MonkeyPatch):
    assert resolve_retry_backoff_ms() == DEFAULT_RETRY_BACKOFF_MS
    monkeypatch.setenv("PDD_RETRY_BACKOFF_MS", "100, 200")
    assert resolve_retry_backoff_ms() == (100, 200)
    monkeypatch.setenv("PDD_RETRY_BACKOFF_MS", "0")
    assert resolve_retry_backoff_ms() == (0,)


def test_looks_rate_limited():
    assert _looks_rate_limited(54001, "") is True
    assert _looks_rate_limited(None, "操作太过频繁，请稍后再试！") is True
    assert _looks_rate_limited(None, "网络繁忙，请不要频繁操作") is True
    assert _looks_rate_limited(4000000, "参数校验失败") is False


# ───────────────────────────────────────────────────── 限流与网络重试


@responses.activate
def test_retry_on_rate_limit_then_success(monkeypatch: pytest.MonkeyPatch):
    """第一次回 54001，退避后第二次成功；不应把异常抛给调用方。"""
    sleeps: list[float] = []
    monkeypatch.setattr("pdd.client.time.sleep", lambda s: sleeps.append(s))

    responses.add(
        responses.POST,
        f"{DEFAULT_API_BASE}/API_PATH",
        json={"success": False, "error_code": 54001, "error_msg": "操作太过频繁"},
        status=200,
    )
    responses.add(
        responses.POST,
        f"{DEFAULT_API_BASE}/API_PATH",
        json={"success": True, "result": {"ok": 1}},
        status=200,
    )

    client = PddClient(min_interval_ms=0, persist_debounce_ms=0)
    data = client.api_post("/API_PATH", json_body={})
    assert data["result"]["ok"] == 1
    assert client.rate_limit_hits == 1
    assert sleeps  # 真的退避过


@responses.activate
def test_retry_exhausted_raises_rate_limited(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("pdd.client.time.sleep", lambda s: None)
    for _ in range(3):
        responses.add(
            responses.POST,
            f"{DEFAULT_API_BASE}/API_PATH",
            json={"success": False, "error_code": 54001, "error_msg": "操作太过频繁"},
            status=200,
        )
    client = PddClient(min_interval_ms=0)
    with pytest.raises(PddRateLimited):
        client.api_post("/API_PATH", json_body={})


@responses.activate
def test_no_retry_on_parameter_error(monkeypatch: pytest.MonkeyPatch):
    """参数错误重试没有意义，必须一次就抛。"""
    sleeps: list[float] = []
    monkeypatch.setattr("pdd.client.time.sleep", lambda s: sleeps.append(s))
    for _ in range(3):
        responses.add(
            responses.POST,
            f"{DEFAULT_API_BASE}/API_PATH",
            json={"success": False, "error_code": 4000000, "error_msg": "参数校验失败"},
            status=200,
        )
    client = PddClient(min_interval_ms=0)
    with pytest.raises(PddApiError):
        client.api_post("/API_PATH", json_body={})
    assert sleeps == []


@responses.activate
def test_network_error_retried_then_wrapped(monkeypatch: pytest.MonkeyPatch):
    """SSL EOF / 连接重置：重试耗尽后统一抛 PddApiError，并记录原因。"""
    import requests

    monkeypatch.setattr("pdd.client.time.sleep", lambda s: None)
    for _ in range(3):
        responses.add(
            responses.POST,
            f"{DEFAULT_API_BASE}/API_PATH",
            body=requests.exceptions.ConnectionError("SSL: UNEXPECTED_EOF_WHILE_READING"),
        )
    client = PddClient(min_interval_ms=0)
    with pytest.raises(PddApiError) as exc:
        client.api_post("/API_PATH", json_body={})
    assert "网络层失败" in str(exc.value)
    assert client.network_retry_hits >= 1
    assert "EOF" in (client.last_network_error or "")


# ───────────────────────────────────────────────────────── 响应判定


@responses.activate
def test_success_false_raises_api_error():
    responses.add(
        responses.POST,
        f"{DEFAULT_API_BASE}/API_PATH",
        json={"success": False, "error_code": 40001, "error_msg": "参数错误"},
        status=200,
    )
    with pytest.raises(PddApiError):
        PddClient(min_interval_ms=0).api_post("/API_PATH", json_body={})


@responses.activate
def test_error_code_1000000_is_success():
    responses.add(
        responses.POST,
        f"{DEFAULT_API_BASE}/API_PATH",
        json={"error_code": 1000000, "result": {"ok": 1}},
        status=200,
    )
    assert PddClient(min_interval_ms=0).api_post("/API_PATH", json_body={})["result"]["ok"] == 1


@responses.activate
def test_redirect_means_expired():
    responses.add(
        responses.GET,
        f"{DEFAULT_API_BASE}/API_PATH",
        status=302,
        headers={"Location": "/login"},
    )
    with pytest.raises(PddSessionExpiredError):
        PddClient(min_interval_ms=0).api_get("/API_PATH")


@responses.activate
def test_html_means_expired():
    responses.add(
        responses.GET,
        f"{DEFAULT_API_BASE}/API_PATH",
        body="<html>login</html>",
        status=200,
        content_type="text/html",
    )
    with pytest.raises(PddSessionExpiredError):
        PddClient(min_interval_ms=0).api_get("/API_PATH")


# ─────────────────────────────────────────────── Cookie 实时落盘


@responses.activate
def test_set_cookie_persisted_immediately(_env: Path):
    from pdd.session.store import AccountStore

    store = AccountStore()
    store.import_cookie_header("店A", "PASS_ID=old-value")

    responses.add(
        responses.POST,
        f"{DEFAULT_API_BASE}/API_PATH",
        json={"success": True, "result": {}},
        status=200,
        headers={"Set-Cookie": "PASS_ID=new-value; Domain=.pinduoduo.com; Path=/"},
    )

    client = PddClient(account="店A", min_interval_ms=0)
    client.load_session()
    assert client.persist_count == 0
    client.api_post("/API_PATH", json_body={})
    assert client.persist_count == 1

    payload = json.loads(Path(store.get("店A").session_file).read_text(encoding="utf-8"))
    values = {c["name"]: c["value"] for c in payload["cookies"]}
    assert values["PASS_ID"] == "new-value"
    assert client.persist_error is None


@responses.activate
def test_unchanged_cookie_not_rewritten(_env: Path):
    from pdd.session.store import AccountStore

    AccountStore().import_cookie_header("店A", "PASS_ID=same")
    responses.add(
        responses.POST,
        f"{DEFAULT_API_BASE}/API_PATH",
        json={"success": True, "result": {}},
        status=200,
    )
    client = PddClient(account="店A", min_interval_ms=0)
    client.load_session()
    client.api_post("/API_PATH", json_body={})
    client.api_post("/API_PATH", json_body={})
    assert client.persist_count == 0


@responses.activate
def test_refuses_to_shrink_session(_env: Path):
    """真机踩过的坑：jar 被清空后只回写一个 api_uid，把 15 个 Cookie 覆盖成 1 个。

    现在落盘前会比对磁盘数量，骤减就拒绝覆盖并记 persist_error。
    """
    from pdd.session.store import AccountStore

    store = AccountStore()
    store.import_cookie_header(
        "店A", "PASS_ID=p1; SUB_PASS_ID=s1; JSESSIONID=j1; api_uid=u1"
    )
    before = json.loads(Path(store.get("店A").session_file).read_text(encoding="utf-8"))

    client = PddClient(account="店A", min_interval_ms=0)
    client.load_session()
    # 模拟「jar 只剩一个 cookie」的异常状态
    client.session.cookies.clear()
    client.session.cookies.set("api_uid", "only", domain=".pinduoduo.com", path="/")

    assert client.save_session() == client.session_target
    after = json.loads(Path(store.get("店A").session_file).read_text(encoding="utf-8"))
    assert len(after["cookies"]) == len(before["cookies"])   # 磁盘没被写坏
    assert client.persist_error and "拒绝落盘" in client.persist_error



# ───────────────────────────────────────────────────── 头与节流


def test_default_headers_and_anti_content():
    client = PddClient(min_interval_ms=0)
    plain = client._default_headers()
    assert "anti-content" not in plain
    assert plain["origin"] == "https://mms.pinduoduo.com"
    assert plain["x-requested-with"] == "XMLHttpRequest"

    client.set_anti_content("ac-123")
    assert client._default_headers()["anti-content"] == "ac-123"
    client.clear_anti_content()
    assert "anti-content" not in client._default_headers()


@responses.activate
def test_throttle_between_requests(monkeypatch: pytest.MonkeyPatch):
    sleeps: list[float] = []
    monkeypatch.setattr("pdd.client.time.sleep", lambda s: sleeps.append(s))
    responses.add(
        responses.GET,
        f"{DEFAULT_API_BASE}/API_PATH",
        json={"success": True, "result": {}},
        status=200,
    )
    client = PddClient(min_interval_ms=300)
    client.api_get("/API_PATH")
    assert sleeps == []
    client.api_get("/API_PATH")
    assert len(sleeps) == 1
