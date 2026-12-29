"""可复用的 边界BI HTTP 客户端。

职责
----
1. 调用 `/auth/login` 完成登录
2. 用 `requests.Session` 自动保存并携带 Cookie（尤其是 `BI-token`、`rsid`）
3. 为后续业务接口提供 `get` / `post`，并在每次请求刷新 `access-referer`

为什么用 Session，而不是每次 `requests.post(...)`？
    登录响应会通过 `Set-Cookie` 下发 HttpOnly Cookie。
    Session 会把 Cookie 存进 CookieJar，后续请求自动带上，行为接近浏览器。
    若每次新建连接且不带 Cookie，看起来“登录成功”了，业务接口仍会判未登录。

第三方库
--------
- requests：同步 HTTP 客户端。比标准库 urllib 更易用，自带 Session、超时、
  表单编码、JSON 解析。爬虫/接口脚本里几乎是默认选择。

标准库（原生库）
--------------
- typing.Any：表示“任意类型”。服务端 JSON 字段类型不稳定时，先用 Any 承接。
- urllib.parse.urljoin：按 URL 规则拼接基址和路径，比手写 f"{base}/{path}" 更稳。
- json：把 Cookie/token 序列化成文件，方便下次进程直接加载，免重复登录。
- pathlib.Path：跨平台路径对象，比纯字符串更好用（.write_text / .read_text）。
"""

from __future__ import annotations

# json：标准库 JSON 编解码。save/load session 时用它把 Cookie 写成可读文本文件。
import json

# time：记录上次 biplugs 请求时刻，用于最小间隔（防短时连打）。
import time

# typing：类型标注辅助。Any 表示不做细类型约束，运行时无额外开销。
from typing import Any

# Path：路径操作。session 默认写在本包目录 `bianjie/.bianjie_session.json`。
from pathlib import Path

# urllib.parse：URL 解析/拼接工具集（标准库，不必装第三方）。
# urljoin("https://a.com/prod/", "/auth/login") → "https://a.com/auth/login"
# 注意：右侧若以 / 开头，会替换基址的 path；所以我们会先规范化斜杠再拼。
# urlparse：从绝对 URL 取出 path，供 access-referer 使用相对路径。
from urllib.parse import urljoin, urlparse

# requests：见模块文档。Session() 可自动管理 Cookie 与连接复用。
import requests

from .crypto import build_access_referer, encrypt_password
from .demand import DEFAULT_PLUGS_BASE, DemandApiError, DemandMixin

# 默认会话文件：落在 bianjie/ 包目录（与业务包同级存放，勿提交）。
from taskhub_core.envload import platform_state_dir  # 会话和设备库跟随设备根目录，不能写入 SDK 安装位置。

_PACKAGE_DIR = platform_state_dir("bianjie")
DEFAULT_SESSION_PATH = _PACKAGE_DIR / ".bianjie_session.json"

# 前端 axios 拦截器里会把这些业务码当成“登录态失效”，触发重新登录/刷新。
# 抓包 JSON 往往仍是 HTTP 200，所以不能只看 status_code，必须看 body.code。
AUTH_EXPIRED_CODES = frozenset({-1, -7, 9901})

# 重新导出，方便 `from bianjie.client import DemandApiError`。
__all__ = ["BianjieClient", "LoginError", "SessionExpiredError", "DemandApiError"]


class LoginError(Exception):
    """业务层登录失败（HTTP 可能是 200，但 JSON 里 code != 0）。

    为什么单独定义异常，而不是只返回 dict？
        调用方可以用 try/except 明确区分“网络问题”和“账号/校验失败”。
        把 code/content/trace 挂在异常上，排障时不用再去翻原始响应。
    """

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        content: Any = None,
        trace: Any = None,
        body: dict | None = None,
    ):
        super().__init__(message)
        self.code = code          # 业务错误码，成功时为 0
        self.content = content    # 服务端提示文案
        self.trace = trace        # 链路追踪 ID，方便对照服务端日志
        self.body = body or {}    # 完整响应体，需要时再细查


class SessionExpiredError(Exception):
    """本地 Session/Cookie 已失效（服务端返回鉴权失败业务码）。

    典型处理：
        1. 清掉内存 Cookie + 删除 `.bianjie_session.json`
        2. 用账号密码重新 login()
        3. save_session() 写回新文件
        4. 重试原来的业务请求（只重试一次，避免死循环）
    """

    def __init__(self, message: str, *, code: Any = None, body: dict | None = None):
        super().__init__(message)
        self.code = code
        self.body = body or {}


class BianjieClient(DemandMixin):
    """面向 biprodapi（登录）+ biplugs（词根等市场数据）的轻量客户端。

    典型用法::

        # 同一进程：登录后立刻调业务接口
        client = BianjieClient()
        client.login(username, password, device_id)
        info = client.get("/auth/info").json()

        # 跨进程：登录一次落盘，下次直接加载再调接口（不必再登录）
        client.save_session()                 # 默认 .bianjie_session.json
        other = BianjieClient()
        other.load_session()
        other.get("/auth/info")

        # 词根需求归类（打 plugs_base，成功时自动解密 data）
        other.root_key_list(
            platform="TX", cate_id="...", date="202410",
            dates_type="month", use_gpt=0, first_cate_id="...",
        )
    """

    def __init__(
        self,
        domain: str = "waai.ecbis.cn",
        api_base: str = "https://biprodapi.ecbis.cn/prod",
        plugs_base: str = DEFAULT_PLUGS_BASE,
        timeout: float = 30,
        min_plugs_interval_ms: float = 1000,
    ) -> None:
        # domain：前端页面域名。登录表单要带 domain 字段，Origin/Referer 也按它拼。
        self.domain = domain
        # api_base：登录与通用业务。前端 axios 在 tower 模式下指向 biprodapi。
        self.api_base = api_base.rstrip("/")
        # plugs_base：词根/市场数据。前端未开 tower 时指向 biplugs；与登录 Cookie 同域。
        self.plugs_base = plugs_base.rstrip("/")
        # timeout：防止服务端卡住时脚本无限等待。
        self.timeout = timeout
        # min_plugs_interval_ms：两次 biplugs 请求之间的最小间隔。
        # 前端对成功响应有约 1s 去重窗口；默认 1000 降低短时连打痕迹。设 0 关闭。
        # 详见 docs/风控说明.md。
        self.min_plugs_interval_ms = max(0.0, float(min_plugs_interval_ms))
        self._last_plugs_request_monotonic: float | None = None
        # Session：连接复用 + Cookie 持久化。这是“模拟已登录浏览器”的关键。
        # 注意：这里的“持久化”只在当前进程内存里；跨进程需要 save_session/load_session。
        self.session = requests.Session()
        # 登录 JSON 里的 token 备份；Cookie 里也会有同名 BI-token。
        self._token: str | None = None

    @property
    def token(self) -> str | None:
        """优先返回登录响应里的 token；没有则回退读 Cookie。"""
        if self._token:
            return self._token
        return self.session.cookies.get("BI-token")

    def save_session(self, path: str | Path | None = None) -> Path:
        """把当前登录态（Cookie + token + 域名配置）写到 JSON 文件。

        为什么要存文件？
            requests.Session 的 Cookie 默认只活在当前进程。
            调试业务接口时，若每次都重新 login，又慢又容易触发风控/验证码。
            落盘后，新开一个脚本只需 load_session() 就能继续带 Cookie 请求。

        文件里有什么？
            - cookies: name/value/domain/path（足够 requests 重建 CookieJar）
            - token / domain / api_base：方便恢复客户端配置

        安全注意：
            该文件 ≈ 登录凭证，等同密码。必须 gitignore，不要分享、不要提交。
        """
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        cookies = []
        # RequestsCookieJar 可迭代出 Cookie 对象；只保存重建请求所需的最小字段。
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
            "plugs_base": self.plugs_base,
            "token": self.token,
            "cookies": cookies,
        }
        # ensure_ascii=False：中文 domain 等保持可读；indent=2：方便人工检查。
        # 首次登录时设备状态目录可能还不存在。
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return target

    def load_session(self, path: str | Path | None = None) -> None:
        """从 JSON 文件恢复登录态，之后可直接 get/post，无需再 login。

        若文件不存在或 Cookie 为空，会抛 FileNotFoundError / ValueError，
        提示调用方先跑一次登录并 save_session。
        """
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        if not target.is_file():
            raise FileNotFoundError(
                f"session file not found: {target}. 请先登录并调用 save_session()。"
            )
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.domain = payload.get("domain") or self.domain
        self.api_base = (payload.get("api_base") or self.api_base).rstrip("/")
        self.plugs_base = (payload.get("plugs_base") or self.plugs_base).rstrip("/")
        self._token = payload.get("token")

        # 清空旧 Cookie，避免和历史脏数据混在一起。
        self.session.cookies.clear()
        for item in payload.get("cookies") or []:
            # set(name, value, domain=..., path=...)：写回 CookieJar。
            # domain 常为 .ecbis.cn，这样 biprodapi.ecbis.cn 请求也会带上。
            self.session.cookies.set(
                item["name"],
                item["value"],
                domain=item.get("domain") or None,
                path=item.get("path") or "/",
            )
        if not self.session.cookies and not self._token:
            raise ValueError(f"session file has no cookies/token: {target}")

    def clear_session(self, path: str | Path | None = None) -> None:
        """清空内存登录态，并删除 Session 文件（如果存在）。

        Cookie 过期后旧文件已经没用，留着只会让下次继续带着坏 Cookie 请求。
        删除后调用方应重新 login + save_session。
        """
        self.session.cookies.clear()
        self._token = None
        target = Path(path) if path is not None else DEFAULT_SESSION_PATH
        if target.is_file():
            target.unlink()

    @staticmethod
    def is_auth_expired(resp_or_body: Any) -> bool:
        """判断响应是否表示登录态过期。

        为什么不能靠文件里的“过期时间”？
            该站点下发的 BI-token（JWT）抓包样本里往往没有标准 exp 字段；
            Cookie 也可能是 Session Cookie。真正是否有效，以服务端业务码为准。

        入参可以是：
            - requests.Response
            - 已解析的 dict（响应 JSON）
        """
        body: dict
        if isinstance(resp_or_body, requests.Response):
            # 401/403 也视为失效（少数网关会这么返回）
            if resp_or_body.status_code in {401, 403}:
                return True
            try:
                body = resp_or_body.json()
            except ValueError:
                return False
        elif isinstance(resp_or_body, dict):
            body = resp_or_body
        else:
            return False
        code = body.get("code")
        try:
            return int(code) in AUTH_EXPIRED_CODES
        except (TypeError, ValueError):
            return False

    def refresh_login(
        self,
        username: str,
        password: str,
        device_id: str,
        *,
        session_path: str | Path | None = None,
    ) -> dict:
        """登录态失效后的标准恢复流程：清旧态 → 重新登录 → 写回 Session 文件。"""
        # 先清内存，避免新旧 Cookie 混用；文件稍后由 save_session 覆盖。
        self.session.cookies.clear()
        self._token = None
        body = self.login(username, password, device_id)
        self.save_session(session_path)
        return body

    def get(
        self,
        path: str,
        params: dict | None = None,
        *,
        base_url: str | None = None,
        **kwargs,
    ) -> requests.Response:
        """GET 封装：自动带 Cookie，并刷新 access-referer。

        base_url：临时覆盖网关（词根接口传 plugs_base）；默认用 self.api_base。
        """
        return self._request("GET", path, params=params, base_url=base_url, **kwargs)

    def post(
        self,
        path: str,
        data: dict | None = None,
        json: dict | None = None,
        *,
        base_url: str | None = None,
        **kwargs,
    ) -> requests.Response:
        """POST 封装。

        - 传 data=...：表单编码（默认 Content-Type）
        - 传 json=...：JSON 编码，并改 Content-Type 为 application/json
        - base_url：临时覆盖网关（demand 打 biplugs）
        """
        return self._request(
            "POST", path, data=data, json_body=json, base_url=base_url, **kwargs
        )

    def request_with_relogin(
        self,
        method: str,
        path: str,
        *,
        username: str,
        password: str,
        device_id: str,
        session_path: str | Path | None = None,
        params: dict | None = None,
        data: dict | None = None,
        json_body: dict | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """发请求；若检测到登录态过期，则自动重登一次并重试原请求。

        适用场景：从 JSON 加载了可能过期的 Cookie，又不想每次手动 login。
        只会重试一次，避免服务端持续返回失效码时死循环打登录接口。
        """
        resp = self._request(
            method,
            path,
            params=params,
            data=data,
            json_body=json_body,
            **kwargs,
        )
        if not self.is_auth_expired(resp):
            return resp

        # 过期：刷新登录态后再打一遍同样的业务请求。
        self.refresh_login(username, password, device_id, session_path=session_path)
        retry = self._request(
            method,
            path,
            params=params,
            data=data,
            json_body=json_body,
            **kwargs,
        )
        if self.is_auth_expired(retry):
            body = self._safe_json(retry)
            raise SessionExpiredError(
                "session still expired after re-login",
                code=body.get("code"),
                body=body,
            )
        return retry

    @staticmethod
    def _safe_json(resp: requests.Response) -> dict:
        try:
            data = resp.json()
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def _pace_plugs_if_needed(self, base_url: str | None) -> None:
        """若本次打 biplugs，则保证距上次 plugs 请求不少于 min_plugs_interval_ms。

        登录 / biprodapi 不受影响，避免拖慢 login。
        """
        if self.min_plugs_interval_ms <= 0:
            return
        effective = (base_url or self.api_base).rstrip("/")
        if effective != self.plugs_base:
            return
        now = time.monotonic()
        last = self._last_plugs_request_monotonic
        if last is not None:
            elapsed_ms = (now - last) * 1000.0
            wait_ms = self.min_plugs_interval_ms - elapsed_ms
            if wait_ms > 0:
                time.sleep(wait_ms / 1000.0)
        self._last_plugs_request_monotonic = time.monotonic()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        data: dict | None = None,
        json_body: dict | None = None,
        base_url: str | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """内部统一发请求，供 get/post/request_with_relogin/demand 复用。"""
        self._pace_plugs_if_needed(base_url)
        # access-referer 的 pathname 只用相对路径，避免把完整 URL 塞进明文。
        rel = path if path.startswith("/") else f"/{path}"
        if path.startswith("http://") or path.startswith("https://"):
            rel = urlparse(path).path or "/"
        headers = self._headers(pathname=rel)
        if json_body is not None:
            headers["Content-Type"] = "application/json;charset=UTF-8"
        headers.update(kwargs.pop("headers", {}) or {})
        timeout = kwargs.pop("timeout", self.timeout)
        url = self._url(path, base_url=base_url)
        method_u = method.upper()
        if method_u == "GET":
            return self.session.get(
                url,
                params=params,
                headers=headers,
                timeout=timeout,
                **kwargs,
            )
        if method_u == "POST":
            return self.session.post(
                url,
                params=params,
                data=data,
                json=json_body,
                headers=headers,
                timeout=timeout,
                **kwargs,
            )
        raise ValueError(f"unsupported method: {method}")

    def _headers(self, pathname: str = "/") -> dict[str, str]:
        """组装接近浏览器 XHR 的请求头。

        关键点说明：
        - Content-Type form-urlencoded：对齐前端默认 Q()/X() 请求编码。
        - Origin / Referer：同源策略与部分服务端校验会看这两个头。
        - X-Requested-With: XMLHttpRequest：标识 Ajax，很多后端用它区分页面导航。
        - access-referer：站点自定义头，每次现算（见 crypto.build_access_referer）。
        """
        origin = f"https://{self.domain}"
        return {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "Origin": origin,
            "Referer": f"{origin}/",
            "X-Requested-With": "XMLHttpRequest",
            "access-referer": build_access_referer(pathname=pathname),
            "Accept": "application/json, text/plain, */*",
        }

    def _url(self, path: str, *, base_url: str | None = None) -> str:
        """把相对路径拼成绝对 URL；若已是 http(s) 则原样返回。

        base_url 用于词根等接口临时切到 plugs_base，而不改掉登录用的 api_base。
        """
        if path.startswith("http://") or path.startswith("https://"):
            return path
        base = (base_url or self.api_base).rstrip("/")
        # urljoin 比裸字符串拼接更稳：处理多余/缺失斜杠。
        return urljoin(base + "/", path.lstrip("/"))

    def login(self, username: str, password: str, device_id: str) -> dict:
        """执行登录并在 Session 中留下认证 Cookie。

        表单字段与前端 `Ut({ userName, password, deviceId, domain, agreementStatus })` 对齐：
        - password：必须是 AES 密文，不能传明文
        - deviceId：设备指纹；浏览器存在 localStorage.__ignore_device_id
        - agreementStatus：用户协议勾选状态，前端固定传 true

        成功后：
        - HTTP 层可能 Set-Cookie: BI-token=...; rsid=...
        - JSON data.token 也会带回同一 JWT，我们缓存到 self._token
        """
        resp = self.session.post(
            self._url("/auth/login"),
            # data=dict 时，requests 会按 x-www-form-urlencoded 编码（与 Content-Type 一致）。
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
        # 先处理 HTTP 层错误（4xx/5xx）。业务码 0/非 0 在 JSON 里另判。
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
