# -*- coding: utf-8 -*-
"""天猫 / 千牛 HTTP 客户端：Cookie Session 落盘 / 加载（对齐 doudian.client）。

设计取舍
--------
- 一期**不实现**账密登录与 H5 签名（``_m_h5_tk`` 等）。
- 登录态来源：浏览器登录卖家中心后，``session import-cookie`` 写入
  ``tmall/.tmall_session.json``，再 ``load_session()`` 复用。
- Session 文件结构与 bianjie/doudian 同形：domain / api_base / token / cookies。
- 默认域 ``myseller.taobao.com``；实际发布页 host 不同时用环境变量或导入参数覆盖。

相关知识点
----------
- requests.Session：跨请求自动携带 Cookie
- CookieJar：name/value/domain/path 足以重建后续请求
- 淘宝卖家常见登录态 Cookie：``cookie2`` / ``_tb_token_`` / ``unb``

标准库 / 第三方
--------------
"""

from __future__ import annotations

# json：Session 文件读写。
import json

# Path：默认落在包目录旁的 ``.tmall_session.json``。
from pathlib import Path

# typing：Cookie / 响应标注。
from typing import Any

# urllib.parse：相对路径拼到 api_base。
from urllib.parse import urljoin

# requests：同步 HTTP；Session 管 Cookie。
import requests

# 会话属于设备，同一平台的不同任务和版本从设备根目录复用。
from taskhub_core.envload import platform_state_dir

_PACKAGE_DIR = platform_state_dir("tmall")

# 点前缀 + gitignore，勿提交仓库。
DEFAULT_SESSION_PATH = _PACKAGE_DIR / ".tmall_session.json"

# 默认发布域（抓包：sell.publish.tmall.com；可用 TMALL_* 覆盖）。
DEFAULT_DOMAIN = "sell.publish.tmall.com"
DEFAULT_API_BASE = "https://sell.publish.tmall.com"

# 类目级联：一级不传 catId；下钻加 catId=<父类目 id>（抓包已确认）。
CATEGORY_CHILDREN_PATH = (
    "/router/asyncOpt.htm?optType=categorySelectChildren&fromSmart=true"
)

# 导入时优先作为 token 落盘的 Cookie；淘宝会话常见 cookie2。
TOKEN_COOKIE_NAME = "cookie2"

# 任一存在即可通过导入校验（不同入口 Cookie 集合不完全一致）。
LOGIN_COOKIE_CANDIDATES = ("cookie2", "_tb_token_", "unb")

# whoami / 探活：响应像未登录页时的关键词（启发式，非业务码）。
_LOGIN_PAGE_HINTS = (
    "login.taobao.com",
    "login.tmall.com",
    "请登录",
    "密码登录",
    "scan-code",
)

__all__ = [
    "DEFAULT_SESSION_PATH",
    "DEFAULT_DOMAIN",
    "DEFAULT_API_BASE",
    "CATEGORY_CHILDREN_PATH",
    "TOKEN_COOKIE_NAME",
    "LOGIN_COOKIE_CANDIDATES",
    "TmallClient",
    "SessionExpiredError",
]


class SessionExpiredError(Exception):
    """登录态失效或探活判定为未登录。

    千牛各接口错误形态不统一；客户端层提供类型，方便 CLI 统一提示重新导入 Cookie。
    """

    def __init__(self, message: str, *, code: Any = None, body: Any = None):
        super().__init__(message)
        self.code = code
        self.body = body


class TmallClient:
    """天猫轻量客户端：只负责 Session 与带 Cookie 的请求。

    典型用法::

        client = TmallClient()
        client.load_session()
        info = client.whoami()
    """

    def __init__(
        self,
        domain: str = DEFAULT_DOMAIN,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 30,
    ) -> None:
        # domain：页面域名，用于 Origin/Referer，贴近浏览器。
        self.domain = domain
        # api_base：默认请求根；可被绝对 URL 覆盖。
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        # _token：Session 文件里备份的主会话 Cookie 值（多为 cookie2）。
        self._token: str | None = None

    @property
    def token(self) -> str | None:
        """优先 payload token；否则从 Cookie 候选里取第一个非空值。"""
        if self._token:
            return self._token
        for name in LOGIN_COOKIE_CANDIDATES:
            value = self.session.cookies.get(name)
            if value:
                return value
        return None

    def save_session(self, path: str | Path | None = None) -> Path:
        """把当前 Cookie + token + 域名配置写到 JSON（等同凭证，勿提交仓库）。"""
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        cookies = []
        for cookie in self.session.cookies:
            cookies.append(
                {
                    "name": cookie.name,
                    "value": cookie.value,
                    "domain": cookie.domain or "",
                    "path": cookie.path or "/",
                }
            )
        payload = {
            "domain": self.domain,
            "api_base": self.api_base,
            "token": self.token,
            "cookies": cookies,
        }
        # 首次登录时设备状态目录可能还不存在。
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return target

    def load_session(self, path: str | Path | None = None) -> None:
        """从 JSON 恢复登录态。"""
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        if not target.is_file():
            raise FileNotFoundError(
                f"session file not found: {target}。"
                "请先: python -m tmall session import-cookie --cookie '...'"
            )
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.domain = payload.get("domain") or self.domain
        self.api_base = (payload.get("api_base") or self.api_base).rstrip("/")
        self._token = payload.get("token")

        self.session.cookies.clear()
        for item in payload.get("cookies") or []:
            self.session.cookies.set(
                item["name"],
                item["value"],
                domain=item.get("domain") or None,
                path=item.get("path") or "/",
            )
        if not self.session.cookies and not self._token:
            raise ValueError(f"session file has no cookies/token: {target}")

    def clear_session(self, path: str | Path | None = None) -> None:
        """清空内存登录态，并删除 Session 文件（若存在）。"""
        self.session.cookies.clear()
        self._token = None
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        if target.is_file():
            target.unlink()

    def _default_headers(self) -> dict[str, str]:
        """浏览器同站感请求头（探活够用；业务接口再按抓包补）。"""
        return {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/157.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Origin": f"https://{self.domain}",
            "Referer": f"https://{self.domain}/",
        }

    def _abs_url(self, path_or_url: str) -> str:
        if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
            return path_or_url
        return urljoin(self.api_base + "/", path_or_url.lstrip("/"))

    def request(
        self,
        method: str,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        data: Any = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        allow_redirects: bool = True,
    ) -> requests.Response:
        """带 Cookie 发请求；不自动解业务码（一期探活需要看原始状态）。"""
        url = self._abs_url(path_or_url)
        merged = self._default_headers()
        if headers:
            merged.update(headers)
        return self.session.request(
            method.upper(),
            url,
            params=params,
            data=data,
            json=json_body,
            headers=merged,
            timeout=self.timeout,
            allow_redirects=allow_redirects,
        )

    def get(self, path_or_url: str, **kwargs: Any) -> requests.Response:
        return self.request("GET", path_or_url, **kwargs)

    def post(self, path_or_url: str, **kwargs: Any) -> requests.Response:
        return self.request("POST", path_or_url, **kwargs)

    @staticmethod
    def looks_like_login_page(text: str, final_url: str = "") -> bool:
        """启发式：正文或最终 URL 像登录页。"""
        blob = f"{final_url}\n{text[:4000]}".lower()
        for hint in _LOGIN_PAGE_HINTS:
            if hint.lower() in blob:
                return True
        return False

    def whoami(self) -> dict[str, Any]:
        """探活登录态：打首页类 URL，根据跳转/正文判断。

        返回结构化摘要，供 CLI 打印；不保证拿到商家昵称（视站点 HTML/JSON 而定）。
        """
        # 先看本地 Cookie 是否具备登录候选。
        present = {
            name: bool(self.session.cookies.get(name))
            for name in LOGIN_COOKIE_CANDIDATES
        }
        if not any(present.values()):
            raise SessionExpiredError(
                "Session 中无 cookie2/_tb_token_/unb，请重新导入登录 Cookie",
                body={"cookies_present": present},
            )

        resp = self.get("/", allow_redirects=True)
        text = resp.text or ""
        final_url = str(resp.url)
        loginish = self.looks_like_login_page(text, final_url)
        summary: dict[str, Any] = {
            "ok": (not loginish) and resp.status_code < 400,
            "http_status": resp.status_code,
            "final_url": final_url,
            "looks_like_login_page": loginish,
            "cookies_present": present,
            "token_masked": _mask(self.token),
            "domain": self.domain,
            "api_base": self.api_base,
        }
        if loginish:
            raise SessionExpiredError(
                "探活像未登录（跳转或正文含登录页特征）",
                code=resp.status_code,
                body=summary,
            )
        return summary

    def probe_urls(self, urls: list[str]) -> list[dict[str, Any]]:
        """对一组 URL/路径发 GET，汇总状态（发布页探活用）。"""
        rows: list[dict[str, Any]] = []
        for item in urls:
            item = (item or "").strip()
            if not item:
                continue
            try:
                resp = self.get(item, allow_redirects=True)
                text = resp.text or ""
                rows.append(
                    {
                        "url": item,
                        "final_url": str(resp.url),
                        "http_status": resp.status_code,
                        "content_type": resp.headers.get("content-type", ""),
                        "looks_like_login_page": self.looks_like_login_page(
                            text, str(resp.url)
                        ),
                        "body_preview": text[:240].replace("\n", " "),
                    }
                )
            except requests.RequestException as exc:
                rows.append(
                    {
                        "url": item,
                        "error": str(exc),
                    }
                )
        return rows


def _mask(token: str | None) -> str:
    """日志脱敏：只打前后缀。"""
    if not token:
        return "(none)"
    if len(token) <= 12:
        return "***"
    return f"{token[:6]}...{token[-6:]}"
