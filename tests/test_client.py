"""client 模块单测：不打真实网络，用 responses mock HTTP。

`responses` 库的作用：
    拦截 requests 发出的 HTTP 调用，按 URL/方法返回我们预设的响应。
    这样可以稳定测试“成功登录 / 业务失败 / 请求头是否带上”，
    又不依赖外网、账号或验证码。

`@responses.activate`：
    进入测试时启用拦截，结束时自动清理，避免污染其它用例。
"""

from pathlib import Path

import responses

from bianjie.client import LoginError, SessionExpiredError, BianjieClient


@responses.activate
def test_login_success_stores_cookies_and_token():
    responses.add(
        responses.POST,
        "https://biprodapi.ecbis.cn/prod/auth/login",
        json={
            "success": True,
            "code": 0,
            "content": None,
            "data": {"token": "tok-abc", "userInfo": None, "hasRadix": None},
            "domain": "waai.ecbis.cn",
            "trace": "trace-1",
        },
        status=200,
        headers={
            "Set-Cookie": "BI-token=tok-abc; Domain=ecbis.cn; Path=/; HttpOnly",
        },
    )
    client = BianjieClient()
    body = client.login("15500000000", "plain-pass", "DEVICE1,DEVICE2")
    assert body["code"] == 0
    assert client.token == "tok-abc"
    assert len(responses.calls) == 1
    req = responses.calls[0].request
    assert "userName=15500000000" in req.body
    assert "agreementStatus=true" in req.body
    assert "access-referer" in req.headers
    assert req.headers["X-Requested-With"] == "XMLHttpRequest"


@responses.activate
def test_login_failure_raises():
    responses.add(
        responses.POST,
        "https://biprodapi.ecbis.cn/prod/auth/login",
        json={"success": False, "code": 1001, "content": "bad", "data": None, "trace": "t2"},
        status=200,
    )
    client = BianjieClient()
    try:
        client.login("u", "p", "d")
        assert False, "expected LoginError"
    except LoginError as exc:
        assert exc.code == 1001
        assert exc.content == "bad"
        assert exc.trace == "t2"


@responses.activate
def test_get_attaches_fresh_access_referer():
    responses.add(
        responses.POST,
        "https://biprodapi.ecbis.cn/prod/auth/login",
        json={"success": True, "code": 0, "data": {"token": "tok"}, "trace": "t"},
        status=200,
    )
    responses.add(
        responses.GET,
        "https://biprodapi.ecbis.cn/prod/auth/info",
        json={"code": 0},
        status=200,
    )
    client = BianjieClient()
    client.login("u", "p", "d")
    client.get("/auth/info")
    assert "access-referer" in responses.calls[1].request.headers


@responses.activate
def test_save_and_load_session_allows_request_without_relogin(tmp_path: Path):
    """登录后落盘，新客户端只 load_session 也能带 Cookie 发请求。"""
    responses.add(
        responses.POST,
        "https://biprodapi.ecbis.cn/prod/auth/login",
        json={"success": True, "code": 0, "data": {"token": "tok-xyz"}, "trace": "t"},
        status=200,
        headers={"Set-Cookie": "BI-token=tok-xyz; Domain=ecbis.cn; Path=/; HttpOnly"},
    )
    responses.add(
        responses.GET,
        "https://biprodapi.ecbis.cn/prod/auth/info",
        json={"code": 0},
        status=200,
    )

    session_file = tmp_path / "session.json"
    client = BianjieClient()
    client.login("u", "p", "d")
    client.save_session(session_file)

    other = BianjieClient()
    other.load_session(session_file)
    assert other.token == "tok-xyz"
    other.get("/auth/info")
    # 第二次请求应带上 Cookie，且不再次打登录接口
    assert len(responses.calls) == 2
    assert "BI-token=tok-xyz" in (responses.calls[1].request.headers.get("Cookie") or "")


def test_is_auth_expired_codes():
    assert BianjieClient.is_auth_expired({"code": -1})
    assert BianjieClient.is_auth_expired({"code": -7})
    assert BianjieClient.is_auth_expired({"code": 9901})
    assert not BianjieClient.is_auth_expired({"code": 0})


@responses.activate
def test_plugs_requests_are_paced_by_min_interval():
    """biplugs 连续请求应被 min_plugs_interval_ms 拉开（防短时连打）。"""
    plugs = "https://biplugs.ecbis.cn/prod"
    responses.add(
        responses.GET,
        f"{plugs}/demand/rootKeyList",
        json={"success": True, "code": 0, "data": None},
        status=200,
    )
    responses.add(
        responses.GET,
        f"{plugs}/demand/rootKeyList",
        json={"success": True, "code": 0, "data": None},
        status=200,
    )
    client = BianjieClient(plugs_base=plugs, min_plugs_interval_ms=50)
    t0 = __import__("time").monotonic()
    client.get("/demand/rootKeyList", base_url=plugs)
    client.get("/demand/rootKeyList", base_url=plugs)
    elapsed_ms = (__import__("time").monotonic() - t0) * 1000
    assert elapsed_ms >= 40
    # biprodapi 不受 plugs 间隔影响：连续两次应很快
    responses.add(
        responses.GET,
        "https://biprodapi.ecbis.cn/prod/auth/info",
        json={"code": 0},
        status=200,
    )
    responses.add(
        responses.GET,
        "https://biprodapi.ecbis.cn/prod/auth/info",
        json={"code": 0},
        status=200,
    )
    t1 = __import__("time").monotonic()
    client.get("/auth/info")
    client.get("/auth/info")
    assert (__import__("time").monotonic() - t1) * 1000 < 40


@responses.activate
def test_request_with_relogin_on_expired_cookie(tmp_path: Path):
    """旧 Cookie 返回鉴权失败码时，自动重登并重试业务请求。"""
    session_file = tmp_path / "session.json"
    # 先造一个“过期”会话文件
    stale = BianjieClient()
    stale._token = "old"
    stale.session.cookies.set("BI-token", "old", domain="ecbis.cn", path="/")
    stale.save_session(session_file)

    responses.add(
        responses.GET,
        "https://biprodapi.ecbis.cn/prod/auth/info",
        json={"code": -1, "content": "unauthorized"},
        status=200,
    )
    responses.add(
        responses.POST,
        "https://biprodapi.ecbis.cn/prod/auth/login",
        json={"success": True, "code": 0, "data": {"token": "new-tok"}, "trace": "t"},
        status=200,
        headers={"Set-Cookie": "BI-token=new-tok; Domain=ecbis.cn; Path=/"},
    )
    responses.add(
        responses.GET,
        "https://biprodapi.ecbis.cn/prod/auth/info",
        json={"code": 0, "data": {"ok": True}},
        status=200,
    )

    client = BianjieClient()
    client.load_session(session_file)
    resp = client.request_with_relogin(
        "GET",
        "/auth/info",
        username="u",
        password="p",
        device_id="d",
        session_path=session_file,
    )
    assert resp.json()["code"] == 0
    assert client.token == "new-tok"
    # 业务 GET(过期) + 登录 POST + 业务 GET(重试)
    assert len(responses.calls) == 3