"""抖店 HTTP 客户端：Cookie Session 落盘 / 加载（对齐 bianjie.client）。

设计取舍
--------
- 本期**不实现**邮箱密码登录（Passport + a_bogus / 验证码成本高）。
- 登录态来源：浏览器登录后，用 `session import-cookie` 写入
  `doudian/.doudian_session.json`，再 `load_session()` 复用。
- Session 文件结构与 bianjie 同形：domain / api_base / token / cookies，
  方便复用 `browser` 公共包与同一套运维习惯。
- 业务请求除 Cookie 外，还要带前端公共 query（抓包对齐）：
  `appid` / `__token` / `_bid` / `_lid`；商品模块 `_bid=ffa_goods`。

相关知识点
----------
- requests.Session：跨请求自动携带 Cookie
- CookieJar：name/value/domain/path 足以重建后续请求
- `__token`：先调 `/common/index/index` 取 `data.token`，再写入后续 URL
- `_lid`：前端 `Date.now().substr(5) + random(4)`，每次请求新生成

标准库 / 第三方
--------------
"""

from __future__ import annotations

# json：Session 文件读写；解析 index 接口。
import json

# random：拼 _lid 的随机四位（对齐前端 Math.random().substr(2,4)）。
import random

# time：毫秒时间戳（对齐 Date.now()）。
import time

# Path：默认落在包目录旁的 `.doudian_session.json`。
from pathlib import Path

# typing：Cookie / payload 标注。
from typing import Any

# urllib.parse：把已有 query 与公共参数合并进 URL。
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# requests：同步 HTTP；Session 管 Cookie。
import requests

# CookieConflictError：同名 Cookie 多域时 Jar.get 会抛，需安全读取。
from requests.cookies import CookieConflictError

# 上架与审核共用设备会话，虚拟环境及安装包版本号不能参与路径计算。
from taskhub_core.envload import platform_state_dir

_PACKAGE_DIR = platform_state_dir("doudian")

# 与 bianjie 一样：默认文件名带点前缀，且已 gitignore。
DEFAULT_SESSION_PATH = _PACKAGE_DIR / ".doudian_session.json"

# 抖店商家后台页面域 / API 根（后续业务接口多数打在同域或子域）。
DEFAULT_DOMAIN = "fxg.jinritemai.com"
DEFAULT_API_BASE = "https://fxg.jinritemai.com"

# 登录成功后常见会话 Cookie；导入时至少要求 sessionid。
TOKEN_COOKIE_NAME = "sessionid"

# 前端公共 query 默认值（首页通知抓包为 fxg_admin；商品发布页为 ffa_goods）。
DEFAULT_APP_ID = "1"
DEFAULT_BID = "ffa_goods"
# 商品发布抓包通常不带 client_type；首页通知等才有。默认空，需要时构造参数传入。
DEFAULT_CLIENT_TYPE = ""

__all__ = ["DoudianClient", "SessionExpiredError", "make_request_lid"]


def make_request_lid() -> str:
    """生成单次请求的 `_lid`（对齐 ffa-goods 前端实现）。

    前端源码：``String(Date.now()).substr(5) + String(Math.random()).substr(2, 4)``
    """
    ms = str(int(time.time() * 1000))
    # substr(5)：去掉时间戳前 5 位，保留后段。
    tail = ms[5:] if len(ms) > 5 else ms
    # Math.random() → "0.xxxx..."，substr(2,4) 取小数点后 4 位数字。
    rand4 = f"{random.random():.16f}"[2:6]
    return f"{tail}{rand4}"


class SessionExpiredError(Exception):
    """登录态失效（HTTP 401/403 或业务码表明未登录）。

    抖店各接口错误码不统一，具体判定可在业务方法里扩展；
    客户端层先提供异常类型，方便 CLI/脚本统一 catch 后提示重新导入 Cookie。
    """

    def __init__(self, message: str, *, code: Any = None, body: dict | None = None):
        super().__init__(message)
        self.code = code
        self.body = body or {}


class DoudianClient:
    """抖店轻量客户端：只负责 Session 与带 Cookie 的请求。

    典型用法::

        # 浏览器登录后导入（见 CLI），再加载
        client = DoudianClient()
        client.load_session()
        client.get("/ecomauth/loginv1/common_login_check", params={...})
    """

    def __init__(
        self,
        domain: str = DEFAULT_DOMAIN,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 30,
        *,
        appid: str = DEFAULT_APP_ID,
        bid: str = DEFAULT_BID,
        client_type: str = DEFAULT_CLIENT_TYPE,
        from_appid: str = "ffa-goods",
        from_page: str | None = None,
    ) -> None:
        # domain：页面域名，用于拼 Origin/Referer，贴近浏览器行为。
        self.domain = domain
        # api_base：默认请求根；业务可再传绝对 URL 或覆盖 base_url。
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        # 公共 query：与前端 axios 拦截器 addGlobalParams 对齐。
        self.appid = appid
        self.bid = bid
        self.client_type = client_type
        # X-TT-From-*：商品模块抓包可见；首页模块可能不同。
        self.from_appid = from_appid
        self.from_page = from_page or f"https://{domain}/ffa/g/create"
        # Session：进程内持久 Cookie；跨进程靠 save/load_session。
        self.session = requests.Session()
        # _token：Session 文件里的 sessionid 备份（≠ 请求里的 __token）。
        self._token: str | None = None
        # _fx_token：/common/index/index 下发的 CSRF 风格业务 token → query __token。
        self._fx_token: str | None = None
        # 影刀/浏览器注入的风控参数（本仓库不生成 a_bogus / msToken）。
        self._risk_params: dict[str, str] = {}
        self._risk_headers: dict[str, str] = {}

    def get_cookie(self, name: str) -> str | None:
        """按名取 Cookie 值；同名多域时不抛 ``CookieConflictError``。

        Playwright / 多 Context 同步时常写入多条同名 Cookie（如
        ``s_v_web_id``）。``RequestsCookieJar.get`` 遇冲突会炸；
        此处优先匹配 ``api_base`` 主机域，否则取第一条非空值。
        """
        key = (name or "").strip()
        if not key:
            return None
        try:
            val = self.session.cookies.get(key)
        except CookieConflictError:
            val = None
            host = (self.domain or "").lstrip(".").lower()
            preferred: str | None = None
            fallback: str | None = None
            for cookie in self.session.cookies:
                if cookie.name != key:
                    continue
                raw = str(cookie.value or "").strip()
                if not raw:
                    continue
                if fallback is None:
                    fallback = raw
                cdom = (cookie.domain or "").lstrip(".").lower()
                if host and (host == cdom or host.endswith("." + cdom) or cdom.endswith(host)):
                    preferred = raw
                    break
            val = preferred if preferred is not None else fallback
        if val is None or str(val).strip() == "":
            return None
        return str(val)

    @property
    def token(self) -> str | None:
        """优先返回 payload 里的 sessionid；没有则回退 Cookie `sessionid`。"""
        if self._token:
            return self._token
        return self.get_cookie(TOKEN_COOKIE_NAME)

    @property
    def fx_token(self) -> str | None:
        """请求 query 里的 `__token`（来自 /common/index/index）。"""
        return self._fx_token

    def set_risk_params(
        self,
        *,
        ms_token: str | None = None,
        a_bogus: str | None = None,
        fx_token: str | None = None,
        verify_fp: str | None = None,
        csrf_token: str | None = None,
        extra_params: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """写入影刀/浏览器侧拿到的风控字段，供后续请求自动合并。

        约定（影刀负责采集，本包只消费）：
        - ``msToken`` / ``a_bogus`` → query
        - ``__token`` 也可由影刀直接给，免再调 index
        - ``verifyFp`` / ``fp`` 可覆盖 Cookie 里的 s_v_web_id
        - ``x-secsdk-csrf-token`` → 请求头
        """
        if fx_token:
            self._fx_token = str(fx_token)
        if ms_token:
            self._risk_params["msToken"] = str(ms_token)
        if a_bogus:
            self._risk_params["a_bogus"] = str(a_bogus)
        if verify_fp:
            self._risk_params["verifyFp"] = str(verify_fp)
            self._risk_params["fp"] = str(verify_fp)
        if csrf_token:
            self._risk_headers["x-secsdk-csrf-token"] = str(csrf_token)
        if extra_params:
            for key, value in extra_params.items():
                if value is None:
                    continue
                self._risk_params[str(key)] = str(value)
        if extra_headers:
            self._risk_headers.update(
                {str(k): str(v) for k, v in extra_headers.items() if v is not None}
            )

    def clear_risk_params(self) -> None:
        """清空影刀注入的风控缓存（Cookie Session 保留）。"""
        self._risk_params.clear()
        self._risk_headers.clear()


    def save_session(self, path: str | Path | None = None) -> Path:
        """把当前 Cookie + token + 域名配置写到 JSON（等同凭证，勿提交仓库）。"""
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        # 仅装 Worker 时设备上可能尚无平台目录，首次保存时创建。
        target.parent.mkdir(parents=True, exist_ok=True)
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
        target.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return target

    def load_session(self, path: str | Path | None = None) -> None:
        """从 JSON 恢复登录态，之后可直接 get/post，无需再登录。"""
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        if not target.is_file():
            raise FileNotFoundError(
                f"session file not found: {target}。"
                "请先: python -m doudian session import-cookie --cookie '...'"
            )
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.domain = payload.get("domain") or self.domain
        self.api_base = (payload.get("api_base") or self.api_base).rstrip("/")
        self._token = payload.get("token")

        self.session.cookies.clear()
        # 同 name+domain+path 只保留最后一条，减轻 Jar 冲突
        seen: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in payload.get("cookies") or []:
            name = str(item.get("name") or "")
            if not name:
                continue
            domain = str(item.get("domain") or "")
            path = str(item.get("path") or "/")
            seen[(name, domain, path)] = item
        for item in seen.values():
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
        self._fx_token = None
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        if target.is_file():
            target.unlink()

    def refresh_fx_token(self) -> str:
        """拉取业务 `__token`。

        对齐前端：``GET /common/index/index?_lib=<Date.now()>``，
        成功时 ``data.token`` 写入后续请求的 query ``__token``。
        本方法自身不递归注入公共参数，避免鸡生蛋。
        """
        lib = str(int(time.time() * 1000))
        url = f"{self.api_base}/common/index/index"
        resp = self.session.get(
            url,
            params={"_lib": lib},
            headers=self._default_headers(include_from=False),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        try:
            body = resp.json()
        except ValueError as exc:
            raise SessionExpiredError(
                f"/common/index/index 返回非 JSON（HTTP {resp.status_code}）"
            ) from exc
        code = body.get("code", body.get("st"))
        if str(code) not in {"0", "0.0"}:
            raise SessionExpiredError(
                f"刷新 __token 失败: code={code} msg={body.get('msg')}",
                code=code,
                body=body if isinstance(body, dict) else {},
            )
        data = body.get("data") or {}
        token = data.get("token") if isinstance(data, dict) else None
        if not token:
            raise SessionExpiredError(
                "刷新 __token 失败: data.token 为空",
                code=code,
                body=body if isinstance(body, dict) else {},
            )
        self._fx_token = str(token)
        return self._fx_token

    def ensure_fx_token(self) -> str:
        """有缓存则复用；否则先 refresh。"""
        if self._fx_token:
            return self._fx_token
        return self.refresh_fx_token()

    def build_common_params(
        self,
        extra: dict[str, Any] | None = None,
        *,
        include_fx_token: bool = True,
        include_verify_fp: bool = True,
    ) -> dict[str, str]:
        """组装前端公共 query（不含 msToken / a_bogus）。

        商品接口（如 submitPredictTask）抓包还会带 msToken、a_bogus；
        这两项由浏览器风控脚本生成，本客户端不伪造，调用方可经
        ``extra`` / ``params`` 透传（例如 Playwright 上下文里取到后再塞）。
        """
        out: dict[str, str] = {
            "appid": str(self.appid),
            "_bid": str(self.bid),
            "_lid": make_request_lid(),
        }
        if self.client_type:
            # 首页通知等接口有 client_type；商品 POST 抓包未必带，保留可关。
            out["client_type"] = str(self.client_type)
        if include_fx_token:
            out["__token"] = self.ensure_fx_token()
        if include_verify_fp:
            # 优先影刀注入；否则用 Cookie s_v_web_id（抓包 verifyFp/fp 同值）。
            fp = (
                self._risk_params.get("verifyFp")
                or self._risk_params.get("fp")
                or self.get_cookie("s_v_web_id")
                or ""
            )
            if fp:
                out["verifyFp"] = fp
                out["fp"] = fp
        # 影刀注入的 msToken / a_bogus 等（不在此生成）。
        out.update(self._risk_params)
        if extra:
            for key, value in extra.items():
                if value is None:
                    continue
                out[str(key)] = str(value)
        return out

    def _default_headers(self, *, include_from: bool = True) -> dict[str, str]:
        """浏览器风格头：Origin/Referer + 商品模块 X-TT-From-*（抓包对齐）。"""
        origin = f"https://{self.domain}"
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Origin": origin,
            "Referer": self.from_page or f"{origin}/",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/157.0.0.0 Safari/537.36"
            ),
        }
        if include_from:
            headers.update(
                {
                    "X-TT-From-Appid": self.from_appid,
                    "X-TT-From-End": "PC",
                    "X-TT-From-Page": self.from_page or f"{origin}/ffa/g/create",
                }
            )
        return headers

    @staticmethod
    def _merge_url_params(url: str, common: dict[str, str]) -> str:
        """把公共参数并入 URL query；同名以 common 覆盖（保证 _lid 新鲜）。"""
        parts = urlsplit(url)
        merged = dict(parse_qsl(parts.query, keep_blank_values=True))
        merged.update(common)
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(merged), parts.fragment)
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        with_common_params: bool = True,
        common_extra: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """统一请求：Cookie + 默认头 +（可选）公共 query。"""
        root = (base_url or self.api_base).rstrip("/")
        if path.startswith("http://") or path.startswith("https://"):
            url = path
        else:
            url = f"{root}/{path.lstrip('/')}"

        # 调用方 params 与公共参数合并后写入 URL；调用方可覆盖（含重放 _lid）。
        user_params = kwargs.pop("params", None) or {}
        if with_common_params:
            common = self.build_common_params(common_extra)
            merged = dict(common)
            merged.update(
                {str(k): str(v) for k, v in user_params.items() if v is not None}
            )
            url = self._merge_url_params(url, merged)
            params = None
        else:
            params = user_params or None

        headers = dict(self._default_headers())
        headers.update(self._risk_headers)
        extra = kwargs.pop("headers", None) or {}
        headers.update(extra)
        return self.session.request(
            method.upper(),
            url,
            params=params,
            headers=headers,
            timeout=kwargs.pop("timeout", self.timeout),
            **kwargs,
        )

    def get(
        self,
        path: str,
        params: dict | None = None,
        *,
        with_common_params: bool = True,
        common_extra: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """GET：Cookie + 公共 query。"""
        return self._request(
            "GET",
            path,
            params=params,
            with_common_params=with_common_params,
            common_extra=common_extra,
            **kwargs,
        )

    def post(
        self,
        path: str,
        data: Any = None,
        json: Any = None,
        *,
        with_common_params: bool = True,
        common_extra: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """POST：Cookie + 公共 query（body 由调用方自备）。"""
        return self._request(
            "POST",
            path,
            data=data,
            json=json,
            with_common_params=with_common_params,
            common_extra=common_extra,
            **kwargs,
        )
