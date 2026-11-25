"""飞书企业自建应用鉴权。

职责
----
用 `app_id` + `app_secret` 换取 `tenant_access_token`，并在过期前复用。
对应开放平台：
POST /open-apis/auth/v3/tenant_access_token/internal

为什么缓存 token？
    token 有效期通常约 2 小时；每次 bitable 请求都重新申请会浪费配额、变慢。
    这里用「提前 60 秒过期」策略，避免边界时刻 401。

标准库 / 第三方
--------------
- time：记录过期时刻（monotonic 不适合跨墙钟；这里用 time.time 对齐 expire 秒数）
- typing：类型标注
- requests：HTTP
"""

from __future__ import annotations

# time：用墙上时钟 + expire 秒数计算本地过期点。
import time

# typing：Any 承接接口 JSON。
from typing import Any

# requests：调用飞书开放平台。
import requests


class FeishuApiError(Exception):
    """飞书开放平台业务失败（HTTP 可能仍是 200，但 JSON code != 0）。"""

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        msg: Any = None,
        body: dict | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.msg = msg
        self.body = body or {}


class FeishuAuth:
    """企业自建应用鉴权客户端。"""

    def __init__(
        self,
        app_id: str,
        app_secret: str,
        *,
        base_url: str = "https://open.feishu.cn",
        timeout: float = 30,
        session: requests.Session | None = None,
    ) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()
        self._token: str | None = None
        # 本地认为 token 失效的 unix 秒；None 表示尚未申请。
        self._expire_at: float | None = None

    def get_tenant_access_token(self, *, force_refresh: bool = False) -> str:
        """返回可用的 tenant_access_token；未过期则直接复用缓存。"""
        now = time.time()
        if (
            not force_refresh
            and self._token
            and self._expire_at is not None
            and now < self._expire_at
        ):
            return self._token

        url = f"{self.base_url}/open-apis/auth/v3/tenant_access_token/internal"
        resp = self.session.post(
            url,
            json={"app_id": self.app_id, "app_secret": self.app_secret},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        body = resp.json()
        if not isinstance(body, dict) or body.get("code") != 0:
            raise FeishuApiError(
                f"get tenant_access_token failed: code={body.get('code')} msg={body.get('msg')}",
                code=body.get("code") if isinstance(body, dict) else None,
                msg=body.get("msg") if isinstance(body, dict) else None,
                body=body if isinstance(body, dict) else {"raw": body},
            )
        token = body.get("tenant_access_token")
        if not token:
            raise FeishuApiError("tenant_access_token missing in response", body=body)
        # expire 为剩余有效秒数；提前 60s 刷新，避开边界。
        expire = int(body.get("expire") or 7200)
        self._token = str(token)
        self._expire_at = now + max(60, expire - 60)
        return self._token
