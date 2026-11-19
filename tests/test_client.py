import responses

from waai.client import LoginError, WaaiClient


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
    client = WaaiClient()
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
    client = WaaiClient()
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
    client = WaaiClient()
    client.login("u", "p", "d")
    client.get("/auth/info")
    assert "access-referer" in responses.calls[1].request.headers