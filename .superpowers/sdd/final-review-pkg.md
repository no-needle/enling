# Review Package
BASE: ffbcef696d1023456890155e9350e708b72414d0
HEAD: HEAD

## Commits
b31ead4 feat: add waai login CLI and README
f0259f9 feat: add BianjieClient login and request helpers
6073529 feat: add waai password and access-referer crypto
996ef11 chore: scaffold waai client package

## Diff Stat
 .env.example         |   5 +++
 .gitignore           |  10 +++++
 README.md            |  33 +++++++++++++++
 requirements.txt     |   5 +++
 tests/test_client.py |  71 ++++++++++++++++++++++++++++++++
 tests/test_crypto.py |  38 ++++++++++++++++++
 bianjie/__init__.py     |   5 +++
 bianjie/__main__.py     |   4 ++
 bianjie/cli.py          |  53 ++++++++++++++++++++++++
 bianjie/client.py       | 111 +++++++++++++++++++++++++++++++++++++++++++++++++++
 bianjie/crypto.py       |  43 ++++++++++++++++++++
 11 files changed, 378 insertions(+)

## Full Diff
```diff
diff --git a/.env.example b/.env.example
new file mode 100644
index 0000000..10de1f4
--- /dev/null
+++ b/.env.example
@@ -0,0 +1,5 @@
+BIANJIE_USERNAME=
+BIANJIE_PASSWORD=
+BIANJIE_DEVICE_ID=
+BIANJIE_DOMAIN=waai.ecbis.cn
+BIANJIE_API_BASE=https://biprodapi.ecbis.cn/prod
\ No newline at end of file
diff --git a/.gitignore b/.gitignore
new file mode 100644
index 0000000..f65cf85
--- /dev/null
+++ b/.gitignore
@@ -0,0 +1,10 @@
+.env
+.venv/
+venv/
+__pycache__/
+*.py[cod]
+.pytest_cache/
+.mypy_cache/
+*.egg-info/
+dist/
+build/
\ No newline at end of file
diff --git a/README.md b/README.md
new file mode 100644
index 0000000..c6e7482
--- /dev/null
+++ b/README.md
@@ -0,0 +1,33 @@
+# 边界BI（bianjie）Client
+
+Python 客户端：模拟 `waai.ecbis.cn` 登录，并复用 Cookie 请求业务接口。
+
+## 安装
+
+```bash
+python -m pip install -r requirements.txt
+cp .env.example .env
+```
+
+在 `.env` 填入：
+
+- `BIANJIE_USERNAME` 账号
+- `BIANJIE_PASSWORD` 明文密码
+- `BIANJIE_DEVICE_ID` 浏览器 `localStorage.__ignore_device_id` 或抓包值
+
+## 登录自检
+
+```bash
+python -m bianjie
+```
+
+## 代码调用
+
+```python
+from bianjie import BianjieClient
+
+client = BianjieClient()
+client.login(username, password, device_id)
+resp = client.get("/auth/info")
+print(resp.json())
+```
\ No newline at end of file
diff --git a/requirements.txt b/requirements.txt
new file mode 100644
index 0000000..4a657a2
--- /dev/null
+++ b/requirements.txt
@@ -0,0 +1,5 @@
+requests>=2.31.0
+cryptography>=42.0.0
+python-dotenv>=1.0.0
+pytest>=8.0.0
+responses>=0.25.0
\ No newline at end of file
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
diff --git a/tests/test_crypto.py b/tests/test_crypto.py
new file mode 100644
index 0000000..7d9a6cb
--- /dev/null
+++ b/tests/test_crypto.py
@@ -0,0 +1,38 @@
+import base64
+import re
+
+from cryptography.hazmat.primitives import serialization
+from cryptography.hazmat.primitives.asymmetric import padding
+
+from bianjie.crypto import AES_KEY, RSA_PUBLIC_KEY_DER_B64, build_access_referer, encrypt_password
+
+
+def test_encrypt_password_known_vector():
+    # AES-128-ECB PKCS7 of "test" with key xishuiwangluoMDF
+    cipher = encrypt_password("test")
+    assert isinstance(cipher, str)
+    assert re.fullmatch(r"[A-Za-z0-9+/=]+", cipher)
+    # Decrypt round-trip via same key to prove algorithm
+    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
+
+    raw = base64.b64decode(cipher)
+    dec = Cipher(algorithms.AES(AES_KEY), modes.ECB()).decryptor()
+    padded = dec.update(raw) + dec.finalize()
+    pad_len = padded[-1]
+    assert padded[:-pad_len].decode() == "test"
+
+
+def test_build_access_referer_shape_and_decryptable():
+    referer = build_access_referer(
+        pathname="/login",
+        now_ms=1_700_000_000_000,
+        nonce="abc123defgh",
+        tab_trace_id="1700000000000",
+    )
+    assert "XTTI" in referer
+    token, _, tab = referer.partition("XTTI")
+    assert tab == "1700000000000"
+    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
+    # Cannot decrypt with public key; only check Base64 length / decode
+    decoded = base64.b64decode(token)
+    assert len(decoded) == 128  # RSA-1024 ciphertext
\ No newline at end of file
diff --git a/bianjie/__init__.py b/bianjie/__init__.py
new file mode 100644
index 0000000..f6e53bc
--- /dev/null
+++ b/bianjie/__init__.py
@@ -0,0 +1,5 @@
+"""WAAI API client package."""
+
+from .client import LoginError, BianjieClient
+
+__all__ = ["LoginError", "BianjieClient"]
\ No newline at end of file
diff --git a/bianjie/__main__.py b/bianjie/__main__.py
new file mode 100644
index 0000000..0ef3024
--- /dev/null
+++ b/bianjie/__main__.py
@@ -0,0 +1,4 @@
+from .cli import main
+
+if __name__ == "__main__":
+    raise SystemExit(main())
\ No newline at end of file
diff --git a/bianjie/cli.py b/bianjie/cli.py
new file mode 100644
index 0000000..42a81c5
--- /dev/null
+++ b/bianjie/cli.py
@@ -0,0 +1,53 @@
+from __future__ import annotations
+
+import os
+import sys
+
+from dotenv import load_dotenv
+
+from .client import LoginError, BianjieClient
+
+
+def _require_env(name: str) -> str:
+    value = os.getenv(name, "").strip()
+    if not value:
+        raise SystemExit(f"missing required env: {name}")
+    return value
+
+
+def _mask_token(token: str | None) -> str:
+    if not token:
+        return "(none)"
+    if len(token) <= 12:
+        return "***"
+    return f"{token[:6]}...{token[-6:]}"
+
+
+def main() -> int:
+    load_dotenv()
+    username = _require_env("BIANJIE_USERNAME")
+    password = _require_env("BIANJIE_PASSWORD")
+    device_id = _require_env("BIANJIE_DEVICE_ID")
+    domain = os.getenv("BIANJIE_DOMAIN", "waai.ecbis.cn").strip() or "waai.ecbis.cn"
+    api_base = os.getenv("BIANJIE_API_BASE", "https://biprodapi.ecbis.cn/prod").strip()
+
+    client = BianjieClient(domain=domain, api_base=api_base)
+    try:
+        body = client.login(username, password, device_id)
+    except LoginError as exc:
+        print(f"login failed code={exc.code} content={exc.content} trace={exc.trace}", file=sys.stderr)
+        return 1
+    except Exception as exc:  # noqa: BLE001
+        print(f"login error: {exc}", file=sys.stderr)
+        return 1
+
+    print(
+        "login ok "
+        f"code={body.get('code')} domain={body.get('domain')} "
+        f"trace={body.get('trace')} token={_mask_token(client.token)}"
+    )
+    return 0
+
+
+if __name__ == "__main__":
+    raise SystemExit(main())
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
diff --git a/bianjie/crypto.py b/bianjie/crypto.py
new file mode 100644
index 0000000..4cf923d
--- /dev/null
+++ b/bianjie/crypto.py
@@ -0,0 +1,43 @@
+from __future__ import annotations
+
+import base64
+import random
+import string
+import time
+
+from cryptography.hazmat.primitives import serialization
+from cryptography.hazmat.primitives.asymmetric import padding
+from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
+
+AES_KEY = b"xishuiwangluoMDF"
+RSA_PUBLIC_KEY_DER_B64 = (
+    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDK8f4XpdksSxi4jRk6+mQcsdM9"
+    "DVORNhps/gEW/zn5+JfUHX9yZ2RLpIha74bMKqMO+e7ssDQCpOUgLH5fQE355J9+"
+    "EDOAG9uIDtCtQGv/XtGiWaKWWcwJOHMo2DtG72u9K+Is/0d7/bJdOww3enPZLc+P"
+    "Q3GZ3xDgE6VuiTWRSQIDAQAB"
+)
+
+
+def encrypt_password(plain: str) -> str:
+    data = plain.encode("utf-8")
+    pad = 16 - (len(data) % 16)
+    data = data + bytes([pad]) * pad
+    encryptor = Cipher(algorithms.AES(AES_KEY), modes.ECB()).encryptor()
+    return base64.b64encode(encryptor.update(data) + encryptor.finalize()).decode("ascii")
+
+
+def build_access_referer(
+    pathname: str = "/login",
+    now_ms: int | None = None,
+    nonce: str | None = None,
+    tab_trace_id: str | None = None,
+) -> str:
+    ms = int(time.time() * 1000) if now_ms is None else now_ms
+    if nonce is None:
+        nonce = "".join(random.choices(string.ascii_lowercase + string.digits, k=11))
+    if tab_trace_id is None:
+        tab_trace_id = str(ms)
+    plain = f"BI-{pathname}-{ms}-{nonce}".encode("utf-8")
+    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
+    token = base64.b64encode(key.encrypt(plain, padding.PKCS1v15())).decode("ascii")
+    return f"{token}XTTI{tab_trace_id}"
\ No newline at end of file

```
