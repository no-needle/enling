# WAAI Login Client Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 落地可复用的 Python `BianjieClient`，用 `.env` 凭据完成登录并封装后续 API 请求。

**Architecture:** `crypto.py` 负责 AES 密码加密与 RSA `access-referer`；`client.py` 持有 `requests.Session` 做登录与通用请求；`cli.py` 读环境变量做一次登录自检。凭据只存在 `.env`，不进仓库。

**Tech Stack:** Python 3、`requests`、`cryptography`、`python-dotenv`、`pytest`、`responses`（HTTP mock）

## Global Constraints

- 不提交真实账号、密码、`deviceId`、token
- 密码加密使用前端回退密钥 `xishuiwangluoMDF`，AES-128-ECB + PKCS7，输出 Base64
- 登录 URL：`https://biprodapi.ecbis.cn/prod/auth/login`（可由 `BIANJIE_API_BASE` 覆盖基址）
- 表单字段：`userName`、`password`、`deviceId`、`domain`、`agreementStatus`
- 仓库当前可能未初始化 git；仅在已有 git 且用户要求时执行 commit 步骤，否则跳过 commit

---

## File Structure

| Path | Responsibility |
|------|----------------|
| `bianjie/__init__.py` | 导出 `BianjieClient`、`LoginError` |
| `bianjie/crypto.py` | `encrypt_password`、`build_access_referer` |
| `bianjie/client.py` | `BianjieClient`、`LoginError`、login/get/post |
| `bianjie/cli.py` | `python -m bianjie.cli` 登录自检 |
| `bianjie/__main__.py` | 转调 `cli.main` |
| `tests/test_crypto.py` | 加密与 referer 单测 |
| `tests/test_client.py` | 登录与请求封装单测（mock HTTP） |
| `requirements.txt` | 运行与测试依赖 |
| `.env.example` | 环境变量模板 |
| `.gitignore` | 忽略 `.env`、venv、缓存 |
| `README.md` | 安装与用法 |

---

### Task 1: 项目脚手架与依赖

**Files:**
- Create: `requirements.txt`
- Create: `.gitignore`
- Create: `.env.example`
- Create: `bianjie/__init__.py`
- Create: `bianjie/__main__.py`

**Interfaces:**
- Consumes: 无
- Produces: 可安装依赖；包入口 `python -m bianjie` 可解析到 `__main__`

- [ ] **Step 1: 写入依赖文件**

```text
requests>=2.31.0
cryptography>=42.0.0
python-dotenv>=1.0.0
pytest>=8.0.0
responses>=0.25.0
```

保存为 `requirements.txt`。

- [ ] **Step 2: 写入 `.gitignore`**

```text
.env
.venv/
venv/
__pycache__/
*.py[cod]
.pytest_cache/
.mypy_cache/
*.egg-info/
dist/
build/
```

- [ ] **Step 3: 写入 `.env.example`**

```env
BIANJIE_USERNAME=
BIANJIE_PASSWORD=
BIANJIE_DEVICE_ID=
BIANJIE_DOMAIN=waai.ecbis.cn
BIANJIE_API_BASE=https://biprodapi.ecbis.cn/prod
```

- [ ] **Step 4: 创建最小包入口**

`bianjie/__init__.py`:

```python
"""WAAI API client package."""

from .client import LoginError, BianjieClient

__all__ = ["LoginError", "BianjieClient"]
```

`bianjie/__main__.py`:

```python
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
```

（此时 `cli.py` 尚未实现；Task 4 补齐前 `python -m bianjie` 会 ImportError，属预期。）

- [ ] **Step 5: 安装依赖**

Run: `python -m pip install -r requirements.txt`  
Expected: 安装成功，无报错

- [ ] **Step 6: Commit（若已有 git 且用户要求）**

```bash
git add requirements.txt .gitignore .env.example bianjie/__init__.py bianjie/__main__.py
git commit -m "chore: scaffold waai client package"
```

否则跳过。

---

### Task 2: crypto 模块（TDD）

**Files:**
- Create: `tests/test_crypto.py`
- Create: `bianjie/crypto.py`

**Interfaces:**
- Consumes: 无
- Produces:
  - `encrypt_password(plain: str) -> str`
  - `build_access_referer(pathname: str = "/login", now_ms: int | None = None, nonce: str | None = None, tab_trace_id: str | None = None) -> str`

- [ ] **Step 1: 写失败测试**

`tests/test_crypto.py`:

```python
import base64
import re

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

from bianjie.crypto import AES_KEY, RSA_PUBLIC_KEY_DER_B64, build_access_referer, encrypt_password


def test_encrypt_password_known_vector():
    # AES-128-ECB PKCS7 of "test" with key xishuiwangluoMDF
    cipher = encrypt_password("test")
    assert isinstance(cipher, str)
    assert re.fullmatch(r"[A-Za-z0-9+/=]+", cipher)
    # Decrypt round-trip via same key to prove algorithm
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    raw = base64.b64decode(cipher)
    dec = Cipher(algorithms.AES(AES_KEY), modes.ECB()).decryptor()
    padded = dec.update(raw) + dec.finalize()
    pad_len = padded[-1]
    assert padded[:-pad_len].decode() == "test"


def test_build_access_referer_shape_and_decryptable():
    referer = build_access_referer(
        pathname="/login",
        now_ms=1_700_000_000_000,
        nonce="abc123defgh",
        tab_trace_id="1700000000000",
    )
    assert "XTTI" in referer
    token, _, tab = referer.partition("XTTI")
    assert tab == "1700000000000"
    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
    # Cannot decrypt with public key; only check Base64 length / decode
    decoded = base64.b64decode(token)
    assert len(decoded) == 128  # RSA-1024 ciphertext
```

- [ ] **Step 2: 跑测试确认失败**

Run: `python -m pytest tests/test_crypto.py -v`  
Expected: FAIL（`ModuleNotFoundError` 或 import 失败）

- [ ] **Step 3: 实现 `bianjie/crypto.py`**

```python
from __future__ import annotations

import base64
import random
import string
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

AES_KEY = b"xishuiwangluoMDF"
RSA_PUBLIC_KEY_DER_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDK8f4XpdksSxi4jRk6+mQcsdM9"
    "DVORNhps/gEW/zn5+JfUHX9yZ2RLpIha74bMKqMO+e7ssDQCpOUgLH5fQE355J9+"
    "EDOAG9uIDtCtQGv/XtGiWaKWWcwJOHMo2DtG72u9K+Is/0d7/bJdOww3enPZLc+P"
    "Q3GZ3xDgE6VuiTWRSQIDAQAB"
)


def encrypt_password(plain: str) -> str:
    data = plain.encode("utf-8")
    pad = 16 - (len(data) % 16)
    data = data + bytes([pad]) * pad
    encryptor = Cipher(algorithms.AES(AES_KEY), modes.ECB()).encryptor()
    return base64.b64encode(encryptor.update(data) + encryptor.finalize()).decode("ascii")


def build_access_referer(
    pathname: str = "/login",
    now_ms: int | None = None,
    nonce: str | None = None,
    tab_trace_id: str | None = None,
) -> str:
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    if nonce is None:
        nonce = "".join(random.choices(string.ascii_lowercase + string.digits, k=11))
    if tab_trace_id is None:
        tab_trace_id = str(ms)
    plain = f"BI-{pathname}-{ms}-{nonce}".encode("utf-8")
    key = serialization.load_der_public_key(base64.b64decode(RSA_PUBLIC_KEY_DER_B64))
    token = base64.b64encode(key.encrypt(plain, padding.PKCS1v15())).decode("ascii")
    return f"{token}XTTI{tab_trace_id}"
```

- [ ] **Step 4: 跑测试确认通过**

Run: `python -m pytest tests/test_crypto.py -v`  
Expected: PASS

- [ ] **Step 5: Commit（可选）**

```bash
git add bianjie/crypto.py tests/test_crypto.py
git commit -m "feat: add waai password and access-referer crypto"
```

---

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

### Task 4: CLI、README、端到端自检

**Files:**
- Create: `bianjie/cli.py`
- Create: `README.md`

**Interfaces:**
- Consumes: `BianjieClient`、`LoginError`；环境变量 `BIANJIE_USERNAME`、`BIANJIE_PASSWORD`、`BIANJIE_DEVICE_ID`、`BIANJIE_DOMAIN`、`BIANJIE_API_BASE`
- Produces: `main() -> int`；`python -m bianjie` 可运行

- [ ] **Step 1: 实现 `bianjie/cli.py`**

```python
from __future__ import annotations

import os
import sys

from dotenv import load_dotenv

from .client import LoginError, BianjieClient


def _require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"missing required env: {name}")
    return value


def _mask_token(token: str | None) -> str:
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"


def main() -> int:
    load_dotenv()
    username = _require_env("BIANJIE_USERNAME")
    password = _require_env("BIANJIE_PASSWORD")
    device_id = _require_env("BIANJIE_DEVICE_ID")
    domain = os.getenv("BIANJIE_DOMAIN", "waai.ecbis.cn").strip() or "waai.ecbis.cn"
    api_base = os.getenv("BIANJIE_API_BASE", "https://biprodapi.ecbis.cn/prod").strip()

    client = BianjieClient(domain=domain, api_base=api_base)
    try:
        body = client.login(username, password, device_id)
    except LoginError as exc:
        print(f"login failed code={exc.code} content={exc.content} trace={exc.trace}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"login error: {exc}", file=sys.stderr)
        return 1

    print(
        "login ok "
        f"code={body.get('code')} domain={body.get('domain')} "
        f"trace={body.get('trace')} token={_mask_token(client.token)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 2: 写 `README.md`**

```markdown
# 边界BI（bianjie）Client

Python 客户端：模拟 `waai.ecbis.cn` 登录，并复用 Cookie 请求业务接口。

## 安装

```bash
python -m pip install -r requirements.txt
cp .env.example .env
```

在 `.env` 填入：

- `BIANJIE_USERNAME` 账号
- `BIANJIE_PASSWORD` 明文密码
- `BIANJIE_DEVICE_ID` 浏览器 `localStorage.__ignore_device_id` 或抓包值

## 登录自检

```bash
python -m bianjie
```

## 代码调用

```python
from bianjie import BianjieClient

client = BianjieClient()
client.login(username, password, device_id)
resp = client.get("/auth/info")
print(resp.json())
```
```

- [ ] **Step 3: 跑单元测试**

Run: `python -m pytest -v`  
Expected: 全部 PASS

- [ ] **Step 4: 本地登录自检（需用户已配置 `.env`）**

Run: `python -m bianjie`  
Expected: 打印 `login ok code=0 ...`；若未配置 `.env`，打印 `missing required env: ...` 并退出码非 0

- [ ] **Step 5: Commit（可选）**

```bash
git add bianjie/cli.py README.md
git commit -m "feat: add waai login CLI and README"
```

---

## Spec Coverage Checklist

| Spec 项 | Task |
|---------|------|
| AES 密码加密 | Task 2 |
| RSA access-referer | Task 2 |
| Session 登录 + Cookie | Task 3 |
| get/post 封装 | Task 3 |
| `.env` 配置 + CLI | Task 1 + 4 |
| `.gitignore` / `.env.example` / README | Task 1 + 4 |
| 不提交真实凭据 | Task 1 `.gitignore` |
| LoginError | Task 3 |

## Self-Review Notes

- 无 TBD/TODO 占位
- 接口名在 Task 2/3/4 间一致：`encrypt_password`、`build_access_referer`、`BianjieClient.login/get/post`
- 首版不做抓包密文兜底（与 spec「首版不做」一致）
