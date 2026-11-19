### Task 3: BianjieClient（TDD）

**Files:**
- Create: `tests/test_client.py`
- Create: `bianjie/client.py`
- Modify: `bianjie/__init__.py`（若导出未就绪则确认）

**Interfaces:**
- Consumes: `encrypt_password`、`build_access_referer`
- Produces:
  - `class LoginError(Exception)` with attributes `code`, `content`, `trace`, `body`
  - `class BianjieClient`
    - `__init__(self, domain: str = "waai.ecbis.cn", api_base: str = "https://biprodapi.ecbis.cn/prod", timeout: float = 30)`
    - `login(self, username: str, password: str, device_id: str) -> dict`
    - `get(self, path: str, params: dict | None = None, **kwargs) -> requests.Response`
    - `post(self, path: str, data: dict | None = None, json: dict | None = None, **kwargs) -> requests.Response`
    - property `token: str | None`（登录后从响应或 Cookie 读取）

- [ ] **Step 1: 写失败测试**

`tests/test_client.py`:

```python
import responses

from bianjie.client import LoginError, BianjieClient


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
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_client.py -v`  
Expected: FAIL（缺少 `waai.client`）

- [ ] **Step 3: 实现 `bianjie/client.py`**

```python
from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import requests

from .crypto import build_access_referer, encrypt_password


class LoginError(Exception):
    def __init__(self, message: str, *, code: Any = None, content: Any = None, trace: Any = None, body: dict | None = None):
        super().__init__(message)
        self.code = code
        self.content = content
        self.trace = trace
        self.body = body or {}


class BianjieClient:
    def __init__(
        self,
        domain: str = "waai.ecbis.cn",
        api_base: str = "https://biprodapi.ecbis.cn/prod",
        timeout: float = 30,
    ) -> None:
        self.domain = domain
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self._token: str | None = None

    @property
    def token(self) -> str | None:
        if self._token:
            return self._token
        return self.session.cookies.get("BI-token")

    def _headers(self, pathname: str = "/") -> dict[str, str]:
        origin = f"https://{self.domain}"
        return {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "Origin": origin,
            "Referer": f"{origin}/",
            "X-Requested-With": "XMLHttpRequest",
            "access-referer": build_access_referer(pathname=pathname),
            "Accept": "application/json, text/plain, */*",
        }

    def _url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return urljoin(self.api_base + "/", path.lstrip("/"))

    def login(self, username: str, password: str, device_id: str) -> dict:
        resp = self.session.post(
            self._url("/auth/login"),
            data={
                "userName": username,
                "password": encrypt_password(password),
                "deviceId": device_id,
                "domain": self.domain,
                "agreementStatus": "true",
            },
            headers=self._headers(pathname="/login"),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        body = resp.json()
        if body.get("code") != 0:
            raise LoginError(
                f"login failed: code={body.get('code')} content={body.get('content')}",
                code=body.get("code"),
                content=body.get("content"),
                trace=body.get("trace"),
                body=body,
            )
        token = ((body.get("data") or {}).get("token")) or None
        self._token = token
        return body

    def get(self, path: str, params: dict | None = None, **kwargs) -> requests.Response:
        headers = self._headers(pathname=path if path.startswith("/") else f"/{path}")
        headers.update(kwargs.pop("headers", {}) or {})
        return self.session.get(
            self._url(path),
            params=params,
            headers=headers,
            timeout=kwargs.pop("timeout", self.timeout),
            **kwargs,
        )

    def post(
        self,
        path: str,
        data: dict | None = None,
        json: dict | None = None,
        **kwargs,
    ) -> requests.Response:
        headers = self._headers(pathname=path if path.startswith("/") else f"/{path}")
        if json is not None:
            headers["Content-Type"] = "application/json;charset=UTF-8"
        headers.update(kwargs.pop("headers", {}) or {})
        return self.session.post(
            self._url(path),
            data=data,
            json=json,
            headers=headers,
            timeout=kwargs.pop("timeout", self.timeout),
            **kwargs,
        )
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_client.py tests/test_crypto.py -v`  
Expected: 全部 PASS

- [ ] **Step 5: Commit（可选）**

```bash
git add bianjie/client.py bianjie/__init__.py tests/test_client.py
git commit -m "feat: add BianjieClient login and request helpers"
```

---
