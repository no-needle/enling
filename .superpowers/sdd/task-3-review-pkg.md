# Review Package
BASE: 6073529bd6eb736c2d3154e8a2adba6a5300aa0a
HEAD: HEAD

## Commits
f0259f9 feat: add BianjieClient login and request helpers

## Diff Stat
 tests/test_client.py |  71 ++++++++++++++++++++++++++++++++
 bianjie/__init__.py     |   7 +---
 bianjie/client.py       | 111 +++++++++++++++++++++++++++++++++++++++++++++++++++
 3 files changed, 184 insertions(+), 5 deletions(-)

## Full Diff
```diff
diff --git a/tests/test_client.py b/tests/test_client.py
new file mode 100644
index 0000000..347d9dc
--- /dev/null
+++ b/tests/test_client.py
@@ -0,0 +1,71 @@
+import responses
+
+from bianjie.client import LoginError, BianjieClient
+
+
+@responses.activate
+def test_login_success_stores_cookies_and_token():
+    responses.add(
+        responses.POST,
+        "https://biprodapi.ecbis.cn/prod/auth/login",
+        json={
+            "success": True,
+            "code": 0,
+            "content": None,
+            "data": {"token": "tok-abc", "userInfo": None, "hasRadix": None},
+            "domain": "waai.ecbis.cn",
+            "trace": "trace-1",
+        },
+        status=200,
+        headers={
+            "Set-Cookie": "BI-token=tok-abc; Domain=ecbis.cn; Path=/; HttpOnly",
+        },
+    )
+    client = BianjieClient()
+    body = client.login("15500000000", "plain-pass", "DEVICE1,DEVICE2")
+    assert body["code"] == 0
+    assert client.token == "tok-abc"
+    assert len(responses.calls) == 1
+    req = responses.calls[0].request
+    assert "userName=15500000000" in req.body
+    assert "agreementStatus=true" in req.body
+    assert "access-referer" in req.headers
+    assert req.headers["X-Requested-With"] == "XMLHttpRequest"
+
+
+@responses.activate
+def test_login_failure_raises():
+    responses.add(
+        responses.POST,
+        "https://biprodapi.ecbis.cn/prod/auth/login",
+        json={"success": False, "code": 1001, "content": "bad", "data": None, "trace": "t2"},
+        status=200,
+    )
+    client = BianjieClient()
+    try:
+        client.login("u", "p", "d")
+        assert False, "expected LoginError"
+    except LoginError as exc:
+        assert exc.code == 1001
+        assert exc.content == "bad"
+        assert exc.trace == "t2"
+
+
+@responses.activate
+def test_get_attaches_fresh_access_referer():
+    responses.add(
+        responses.POST,
+        "https://biprodapi.ecbis.cn/prod/auth/login",
+        json={"success": True, "code": 0, "data": {"token": "tok"}, "trace": "t"},
+        status=200,
+    )
+    responses.add(
+        responses.GET,
+        "https://biprodapi.ecbis.cn/prod/auth/info",
+        json={"code": 0},
+        status=200,
+    )
+    client = BianjieClient()
+    client.login("u", "p", "d")
+    client.get("/auth/info")
+    assert "access-referer" in responses.calls[1].request.headers
\ No newline at end of file
diff --git a/bianjie/__init__.py b/bianjie/__init__.py
index 67cade8..f6e53bc 100644
--- a/bianjie/__init__.py
+++ b/bianjie/__init__.py
@@ -1,8 +1,5 @@
 """WAAI API client package."""
 
-try:
-    from .client import LoginError, BianjieClient
+from .client import LoginError, BianjieClient
 
-    __all__ = ["LoginError", "BianjieClient"]
-except ImportError:
-    __all__: list[str] = []
\ No newline at end of file
+__all__ = ["LoginError", "BianjieClient"]
\ No newline at end of file
diff --git a/bianjie/client.py b/bianjie/client.py
new file mode 100644
index 0000000..2d11d04
--- /dev/null
+++ b/bianjie/client.py
@@ -0,0 +1,111 @@
+from __future__ import annotations
+
+from typing import Any
+from urllib.parse import urljoin
+
+import requests
+
+from .crypto import build_access_referer, encrypt_password
+
+
+class LoginError(Exception):
+    def __init__(self, message: str, *, code: Any = None, content: Any = None, trace: Any = None, body: dict | None = None):
+        super().__init__(message)
+        self.code = code
+        self.content = content
+        self.trace = trace
+        self.body = body or {}
+
+
+class BianjieClient:
+    def __init__(
+        self,
+        domain: str = "waai.ecbis.cn",
+        api_base: str = "https://biprodapi.ecbis.cn/prod",
+        timeout: float = 30,
+    ) -> None:
+        self.domain = domain
+        self.api_base = api_base.rstrip("/")
+        self.timeout = timeout
+        self.session = requests.Session()
+        self._token: str | None = None
+
+    @property
+    def token(self) -> str | None:
+        if self._token:
+            return self._token
+        return self.session.cookies.get("BI-token")
+
+    def _headers(self, pathname: str = "/") -> dict[str, str]:
+        origin = f"https://{self.domain}"
+        return {
+            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
+            "Origin": origin,
+            "Referer": f"{origin}/",
+            "X-Requested-With": "XMLHttpRequest",
+            "access-referer": build_access_referer(pathname=pathname),
+            "Accept": "application/json, text/plain, */*",
+        }
+
+    def _url(self, path: str) -> str:
+        if path.startswith("http://") or path.startswith("https://"):
+            return path
+        return urljoin(self.api_base + "/", path.lstrip("/"))
+
+    def login(self, username: str, password: str, device_id: str) -> dict:
+        resp = self.session.post(
+            self._url("/auth/login"),
+            data={
+                "userName": username,
+                "password": encrypt_password(password),
+                "deviceId": device_id,
+                "domain": self.domain,
+                "agreementStatus": "true",
+            },
+            headers=self._headers(pathname="/login"),
+            timeout=self.timeout,
+        )
+        resp.raise_for_status()
+        body = resp.json()
+        if body.get("code") != 0:
+            raise LoginError(
+                f"login failed: code={body.get('code')} content={body.get('content')}",
+                code=body.get("code"),
+                content=body.get("content"),
+                trace=body.get("trace"),
+                body=body,
+            )
+        token = ((body.get("data") or {}).get("token")) or None
+        self._token = token
+        return body
+
+    def get(self, path: str, params: dict | None = None, **kwargs) -> requests.Response:
+        headers = self._headers(pathname=path if path.startswith("/") else f"/{path}")
+        headers.update(kwargs.pop("headers", {}) or {})
+        return self.session.get(
+            self._url(path),
+            params=params,
+            headers=headers,
+            timeout=kwargs.pop("timeout", self.timeout),
+            **kwargs,
+        )
+
+    def post(
+        self,
+        path: str,
+        data: dict | None = None,
+        json: dict | None = None,
+        **kwargs,
+    ) -> requests.Response:
+        headers = self._headers(pathname=path if path.startswith("/") else f"/{path}")
+        if json is not None:
+            headers["Content-Type"] = "application/json;charset=UTF-8"
+        headers.update(kwargs.pop("headers", {}) or {})
+        return self.session.post(
+            self._url(path),
+            data=data,
+            json=json,
+            headers=headers,
+            timeout=kwargs.pop("timeout", self.timeout),
+            **kwargs,
+        )
\ No newline at end of file

```
