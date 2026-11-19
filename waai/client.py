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


class WaaiClient:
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