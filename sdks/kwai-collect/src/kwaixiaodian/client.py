"""快手小店生意通 HTTP 客户端：Cookie Session + 协作视频列表。

设计取舍
--------
- **不实现**纯 HTTP 账密登录（RSA + kws/kww/Sig4/验证码成本高）。
- 登录态来源：浏览器登录后，`session import-cookie` 写入
  `kwaixiaodian/.kwaixiaodian_session.json`，再 `load_session()` 复用。
- Session 结构对齐 bianjie/doudian：domain / api_base / token / cookies。
- `photo/list` 成功业务码是 **200**（不是常见的 1）；参数字段必须是
  `{ "value": [...] }`，与前端 mybricks formateParams 对齐。

相关知识点
----------
- requests.Session：跨请求自动携带 Cookie
- CookieJar：name/value/domain/path 足以重建后续请求
- trace-id：前端形如 `1.0.0.<ms>.<seq>`，网关请求常见

标准库 / 第三方
--------------
"""

from __future__ import annotations

# json：Session 文件读写。
import json

# time：毫秒时间戳，拼 trace-id。
import time

# date / timedelta：默认 SEVEN_DAY 对比窗口。
from datetime import date, timedelta

# Path：默认 Session 落在包目录。
from pathlib import Path

# typing：响应 / Cookie 标注。
from typing import Any

# requests：同步 HTTP；Session 管 Cookie。
import requests

# 会话属于设备，同一平台的不同任务和版本从设备根目录复用。
from taskhub_core.envload import platform_state_dir

_PACKAGE_DIR = platform_state_dir("kwaixiaodian")

# 与 bianjie/doudian 一样：点前缀 + gitignore。
DEFAULT_SESSION_PATH = _PACKAGE_DIR / ".kwaixiaodian_session.json"

DEFAULT_DOMAIN = "syt.kwaixiaodian.com"
DEFAULT_API_BASE = "https://syt.kwaixiaodian.com"

# 商家 API 登录态 Cookie（抓包必需）；导入时校验。
TOKEN_COOKIE_NAME = "kshop.api_st"
REQUIRED_COOKIE_NAMES = ("kshop.api_st", "kshop.api_ph", "did")

# 协作视频列表（slimCollaborationDetail）。
PHOTO_LIST_PATH = "/rest/business/gateway/photo/list"
PHOTO_LIST_SERVICE_CODE = "getSytSlrColltypePhotoListServiceV2"
# 本接口成功码是 200；少数网关接口仍用 1。
PHOTO_LIST_OK_RESULTS = frozenset({1, 200})

# 协作详情页 Referer（对齐浏览器）。
COLLAB_REFERER = (
    "https://syt.kwaixiaodian.com/zones/collaboration/slimCollaborationDetail"
)

__all__ = [
    "DEFAULT_SESSION_PATH",
    "DEFAULT_DOMAIN",
    "DEFAULT_API_BASE",
    "TOKEN_COOKIE_NAME",
    "REQUIRED_COOKIE_NAMES",
    "PHOTO_LIST_PATH",
    "PHOTO_LIST_SERVICE_CODE",
    "KwaixiaodianClient",
    "PhotoListError",
    "SessionExpiredError",
    "value_field",
    "default_seven_day_window",
]


def value_field(x: Any) -> dict[str, list[Any]]:
    """前端 formateParams：标量 → ``{"value": [x]}``。

    pageNum/pageSize 必须是数字；日期是 ``YYYY-MM-DD`` 字符串。
    """
    return {"value": [x]}


def default_seven_day_window(
    *,
    today: date | None = None,
) -> dict[str, str]:
    """对齐前端默认 SEVEN_DAY：昨天往前 7 天当期，再往前 7 天对比期。"""
    end = (today or date.today()) - timedelta(days=1)
    start = end - timedelta(days=6)
    cmp_end = start - timedelta(days=1)
    cmp_start = cmp_end - timedelta(days=6)
    return {
        "current_start": start.isoformat(),
        "current_end": end.isoformat(),
        "compare_start": cmp_start.isoformat(),
        "compare_end": cmp_end.isoformat(),
    }


class SessionExpiredError(Exception):
    """登录态失效（业务码 / HTTP 表明未登录）。"""

    def __init__(self, message: str, *, code: Any = None, body: dict | None = None):
        super().__init__(message)
        self.code = code
        self.body = body or {}


class PhotoListError(Exception):
    """photo/list 业务失败（HTTP 可能仍是 200）。"""

    def __init__(
        self,
        message: str,
        *,
        result: Any = None,
        body: dict | None = None,
    ):
        super().__init__(message)
        self.result = result
        self.body = body or {}


class KwaixiaodianClient:
    """生意通轻量客户端：Session + 带 Cookie 的网关请求。

    典型用法::

        client = KwaixiaodianClient()
        client.load_session()
        body = client.photo_list(page_num=1, page_size=10)
    """

    def __init__(
        self,
        domain: str = DEFAULT_DOMAIN,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 30,
    ) -> None:
        self.domain = domain
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        # token：备份自 kshop.api_st，便于日志脱敏展示。
        self._token: str | None = None

    @property
    def token(self) -> str | None:
        """优先 payload.token；否则回退 Cookie `kshop.api_st`。"""
        if self._token:
            return self._token
        return self.session.cookies.get(TOKEN_COOKIE_NAME)

    def save_session(self, path: str | Path | None = None) -> Path:
        """把当前 Cookie + token + 域名配置写到 JSON（等同凭证，勿提交）。"""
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
                "请先: python -m kwaixiaodian session import-cookie --cookie '...'"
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

    def _default_headers(self, *, referer: str | None = None) -> dict[str, str]:
        """对齐浏览器网关头：kpn/kpf + Origin/Referer + trace-id。"""
        origin = f"https://{self.domain}"
        return {
            "accept": "application/json",
            "content-type": "application/json",
            "origin": origin,
            "referer": referer or f"{origin}/",
            "kpf": "PC_WEB",
            "kpn": "KWAIXIAODIAN",
            "trace-id": f"1.0.0.{int(time.time() * 1000)}.13",
            "user-agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/157.0.0.0 Safari/537.36"
            ),
        }

    def _url(self, path: str, *, base_url: str | None = None) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        root = (base_url or self.api_base).rstrip("/")
        return f"{root}/{path.lstrip('/')}"

    def get(self, path: str, **kwargs: Any) -> requests.Response:
        """GET：自动带 Cookie 与默认头。"""
        headers = self._default_headers()
        headers.update(kwargs.pop("headers", None) or {})
        return self.session.get(
            self._url(path),
            headers=headers,
            timeout=kwargs.pop("timeout", self.timeout),
            **kwargs,
        )

    def post(
        self,
        path: str,
        *,
        json_body: Any = None,
        data: Any = None,
        referer: str | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """POST：自动带 Cookie 与默认头。

        传 ``json_body=`` 时用 requests 的 json= 编码；
        需要精确 content-length（与抓包一致）时可自行 dumps 后传 data=。
        """
        headers = self._default_headers(referer=referer)
        headers.update(kwargs.pop("headers", None) or {})
        return self.session.post(
            self._url(path),
            headers=headers,
            json=json_body,
            data=data,
            timeout=kwargs.pop("timeout", self.timeout),
            **kwargs,
        )

    def build_photo_list_body(
        self,
        *,
        page_num: int = 1,
        page_size: int = 10,
        current_start: str | None = None,
        current_end: str | None = None,
        compare_start: str | None = None,
        compare_end: str | None = None,
        collaborate_type: str = "ALL",
        time_range: str = "SEVEN_DAY",
        sort_field: str = "uploadTime",
        sort_type: str = "descend",
    ) -> dict[str, Any]:
        """组装与浏览器一致的 photo/list Request Payload。"""
        window = default_seven_day_window()
        return {
            "serviceCode": PHOTO_LIST_SERVICE_CODE,
            "param": {
                "timeRange": value_field(time_range),
                "currentStartDay": value_field(
                    current_start or window["current_start"]
                ),
                "currentEndDay": value_field(current_end or window["current_end"]),
                "compareStartDay": value_field(
                    compare_start or window["compare_start"]
                ),
                "compareEndDay": value_field(compare_end or window["compare_end"]),
                "collaborateType": value_field(collaborate_type),
                "sortField": value_field(sort_field),
                "sortType": value_field(sort_type),
                "pageNum": value_field(int(page_num)),
                "pageSize": value_field(int(page_size)),
            },
        }

    def photo_list(
        self,
        *,
        page_num: int = 1,
        page_size: int = 10,
        current_start: str | None = None,
        current_end: str | None = None,
        compare_start: str | None = None,
        compare_end: str | None = None,
        collaborate_type: str = "ALL",
        time_range: str = "SEVEN_DAY",
        sort_field: str = "uploadTime",
        sort_type: str = "descend",
    ) -> dict[str, Any]:
        """POST ``/rest/business/gateway/photo/list``，返回完整 JSON。

        成功：``result in {1, 200}`` 且 ``data`` 非空。
        ``data.data`` 为列表，``data.total`` 为总量。
        """
        body = self.build_photo_list_body(
            page_num=page_num,
            page_size=page_size,
            current_start=current_start,
            current_end=current_end,
            compare_start=compare_start,
            compare_end=compare_end,
            collaborate_type=collaborate_type,
            time_range=time_range,
            sort_field=sort_field,
            sort_type=sort_type,
        )
        # separators 压缩，content-length 与抓包一致（成功样例为 423）。
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        resp = self.post(
            PHOTO_LIST_PATH,
            data=raw.encode("utf-8"),
            referer=COLLAB_REFERER,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("result") not in PHOTO_LIST_OK_RESULTS or not data.get("data"):
            raise PhotoListError(
                f"photo/list failed: result={data.get('result')} "
                f"msg={data.get('errorMsg') or data.get('msg') or data.get('error_msg')}",
                result=data.get("result"),
                body=data if isinstance(data, dict) else {},
            )
        return data
