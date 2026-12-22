"""拼多多商家后台 HTTP 客户端基座：Cookie Session + 通用 API 调用。

本文件职责
----------
1. 维护 ``mms.pinduoduo.com``（拼多多商家后台）的登录态：Session 落盘 / 恢复 / 清理。
2. 提供与浏览器对齐的通用 GET / POST 封装（默认头、Referer、节流间隔）。
3. 预留 ``anti-content`` 注入点：拼多多后台大量接口要求请求头 ``anti-content``，
   该值由前端 JS（webpack 打包的反爬模块）动态生成，不属于本层的职责范围，
   由调用方（浏览器侧 / 复现脚本 / 后续 ``pdd.anti_content``）生成后 ``set_anti_content`` 注入。

设计取舍（为什么这么写）
------------------------
- **不实现纯 HTTP 账密登录**：拼多多后台登录含图形/滑块验证码、``anti-content``、
  风控 ``verify`` 二次校验，纯 HTTP 复现成本高且极易被判定异常客户端。
  登录态来源统一为「浏览器登录 → 导入 Cookie」，与 ``bianjie`` / ``doudian`` /
  ``kwaixiaodian`` 完全一致，方便同事之间共用一套 Session 流程。
- **Session 结构对齐其他业务包**：``domain`` / ``api_base`` / ``token`` / ``cookies``，
  这样 ``common.browser`` 的 session 工具（``build_session_payload`` 等）可以直接复用。
- **节流（min_request_interval_ms）**：拼多多对后台接口的调用频率比抖店敏感，
  短时间连打容易触发风控页（验证码 / 登录态失效）。默认每次请求之间至少间隔
  300ms，可用环境变量 ``PDD_MIN_REQUEST_INTERVAL_MS`` 调大或设 0 关闭。
- **多账号 + Cookie 实时回写**：``PddClient(account="哇爱-旗舰店")`` 会把该账号的
  Session 文件路径交给 ``pdd.session.store.AccountStore``；每次请求结束后比较
  Cookie 指纹，**变了就立刻原子落盘**（默认零防抖，可 ``PDD_COOKIE_PERSIST_MS`` 调）。
  这样浏览器/服务端滚动刷新 ``PASS_ID`` 时，本地文件始终是最新值，
  第二天跑批不会再撞「明明昨天还能用，今天 43001」。
  为什么不做成「退出时统一保存」：跑批进程是被调度器 kill 的，退出钩子不保证执行。

相关知识点速览
--------------
- ``requests.Session``：跨请求自动携带 Cookie，等价于浏览器的 Cookie 罐。
- CookieJar：只要 ``name/value/domain/path`` 四个字段就能重建后续请求的登录态。
- ``anti-content``：拼多多前端反爬头。浏览器里是 JS 现算的密文串，服务端会
  与 Cookie、UA、时间戳一起校验；缺失时典型表现是返回「系统繁忙」或直接 403。
- ``error_code`` 双约定：拼多多侧存在两套成功标识——商家后台接口多为
  ``success: true``，而部分内部/mobile 风格接口用 ``error_code == 1000000``
  表示成功。本模块两种都认（``SUCCESS_ERROR_CODES``），避免同事按不同接口
  调试时误判为失败。

标准库 / 第三方依赖
------------------
"""

from __future__ import annotations

# json：Session 文件读写；以及 CLI 传 ``--json`` 时的解析/序列化。
import json

# os：读 ``PDD_*`` 环境变量（Session 路径、域名、节流间隔）。
import os

# random：请求间隔随机化——固定节奏太像脚本，容易被风控盯上。
import random

# time：毫秒时间戳（拼多多部分接口要求 ``timestamp`` 参数）+ 请求节流计时。
import time

# contextlib.contextmanager：定义一个临时上下文，上传取签期间切换本地
# anti-content 生成方式，退出时恢复，避免污染同一客户端的后续请求。
from contextlib import contextmanager

# Path：默认 Session 落盘在包目录，和 bianjie/doudian 保持同样的相对位置。
from pathlib import Path

# typing：响应体与 Cookie 的类型标注，便于同事看签名就知道结构。
from typing import Any

# requests：同步 HTTP 客户端。用 Session 而不是裸 requests.get，
# 是因为要跨请求自动复用 Cookie（登录态）与连接池。
import requests

_PACKAGE_DIR = Path(__file__).resolve().parent

# 点前缀 + 已 gitignore：与其他业务包的 Session 文件命名习惯一致。
DEFAULT_SESSION_PATH = _PACKAGE_DIR / ".pdd_session.json"

# 拼多多商家后台（商家端 PC 站）。若后续要做多多进宝/开放平台，另开业务包。
DEFAULT_DOMAIN = "mms.pinduoduo.com"
DEFAULT_API_BASE = "https://mms.pinduoduo.com"

# 商家后台主登录态 Cookie。``PASS_ID`` 失效即视为未登录。
TOKEN_COOKIE_NAME = "PASS_ID"

# 导入时强校验的 Cookie：只要登录成功就一定存在的那一个。
REQUIRED_COOKIE_NAMES = ("PASS_ID",)

# 建议一并导入的 Cookie（缺了部分接口会降级或返回「无权限」）。
# TODO(pdd): 抓包确认后按实际接口补齐，例如多店铺场景的 ``SUB_PASS_ID`` /
# ``SUB_SYSTEM_ID``，以及 ``JSESSIONID`` / ``api_uid`` / ``mms_b84d1838``。
RECOMMENDED_COOKIE_NAMES = (
    "PASS_ID",
    "SUB_PASS_ID",
    "SUB_SYSTEM_ID",
    "JSESSIONID",
    "api_uid",
)

# 浏览器里打开商家后台的默认 Referer，与抓包对齐。
DEFAULT_REFERER = "https://mms.pinduoduo.com/home/"

# 成功业务码：0 为通用约定；1000000 是拼多多内部 API 的「成功」。
SUCCESS_ERROR_CODES = frozenset({0, 1000000})

# 默认请求最小间隔（毫秒）。见模块 docstring「设计取舍·节流」。
DEFAULT_MIN_INTERVAL_MS = 300

# 请求间隔的随机区间（毫秒）。固定间隔的节奏太规整，容易被风控判成脚本，
# 所以默认在 [3000, 5000] 之间每次随机取一个值。
# 想调整就设 PDD_REQUEST_DELAY_MIN_MS / PDD_REQUEST_DELAY_MAX_MS。
DEFAULT_REQUEST_DELAY_RANGE_MS = (3000, 5000)

# Cookie 变化后落盘的最小间隔（毫秒）。0 = 每次变化立刻写（默认，最实时）。
# 高频批量上架时如果磁盘 IO 成为瓶颈，用 ``PDD_COOKIE_PERSIST_MS`` 调到 2000~5000。
DEFAULT_PERSIST_DEBOUNCE_MS = 0

# 索引里 ``checked_at`` 的刷新节流（毫秒）：避免每个请求都去改 accounts.json。
# 登录态缓存不需要秒级精度，一分钟记一次「上次确认可用」足够。
DEFAULT_CHECKED_REFRESH_MS = 60_000

# 与浏览器一致的 UA（拼多多会校验 UA 与 Cookie 的一致性）。
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/157.0.0.0 Safari/537.36"
)

__all__ = [
    "DEFAULT_SESSION_PATH",
    "DEFAULT_DOMAIN",
    "DEFAULT_API_BASE",
    "TOKEN_COOKIE_NAME",
    "REQUIRED_COOKIE_NAMES",
    "RECOMMENDED_COOKIE_NAMES",
    "DEFAULT_REFERER",
    "SUCCESS_ERROR_CODES",
    "DEFAULT_MIN_INTERVAL_MS",
    "DEFAULT_REQUEST_DELAY_RANGE_MS",
    "DEFAULT_PERSIST_DEBOUNCE_MS",
    "DEFAULT_CHECKED_REFRESH_MS",
    "PddClient",
    "PddApiError",
    "PddRateLimited",
    "PddSessionExpiredError",
    "RATE_LIMIT_HINTS",
    "resolve_min_interval_ms",
    "resolve_delay_range_ms",
    "resolve_persist_debounce_ms",
    "now_ms",
]


def resolve_retry_backoff_ms() -> tuple[int, ...]:
    """读 ``PDD_RETRY_BACKOFF_MS``（逗号分隔毫秒），缺省用 :data:`DEFAULT_RETRY_BACKOFF_MS`。

    想完全关掉退避重试就设 ``PDD_RETRY_BACKOFF_MS=`` 之外的 ``0``：只有一项 0，
    表示「遇到限流立刻放弃」。
    """
    raw = (os.getenv("PDD_RETRY_BACKOFF_MS") or "").strip()
    if not raw:
        return DEFAULT_RETRY_BACKOFF_MS
    parts: list[int] = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        try:
            parts.append(max(0, int(token)))
        except ValueError:
            continue
    return tuple(parts) if parts else DEFAULT_RETRY_BACKOFF_MS


def _looks_rate_limited(code: Any, message: str) -> bool:
    """判断这次失败是不是「限流类」错误（可安全重试）。"""
    try:
        if code is not None and int(code) in RATE_LIMIT_CODES:
            return True
    except (TypeError, ValueError):
        pass
    text = message or ""
    return any(hint in text for hint in RATE_LIMIT_HINTS)



def resolve_persist_debounce_ms(default: int = DEFAULT_PERSIST_DEBOUNCE_MS) -> int:
    """读 ``PDD_COOKIE_PERSIST_MS``：Cookie 变化后最少隔多久才落盘。

    默认 0（立刻写）。取值为负按 0 处理，非数字回退默认。
    """
    raw = (os.getenv("PDD_COOKIE_PERSIST_MS") or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(value, 0)



def now_ms() -> int:
    """返回当前毫秒时间戳（拼多多多个接口需要 ``_`` 或 ``timestamp`` 抖动用）。"""
    return int(time.time() * 1000)


def _now_iso() -> str:
    """本地时区 ISO 时间（秒级），写进 ``accounts.json`` 的 ``checked_at``。

    用 ``datetime`` 而不是 ``time.strftime("%z")``：后者给 ``+0800``，
    ISO 8601 习惯是 ``+08:00``，两者混用会让人肉对比时间线时看花眼。
    """
    from datetime import datetime

    return datetime.now().astimezone().isoformat(timespec="seconds")


def resolve_delay_range_ms(
    default: tuple[int, int] = DEFAULT_REQUEST_DELAY_RANGE_MS,
) -> tuple[int, int]:
    """读请求间隔的随机区间，返回 ``(最小毫秒, 最大毫秒)``。

    环境变量：

    - ``PDD_REQUEST_DELAY_MIN_MS`` / ``PDD_REQUEST_DELAY_MAX_MS``：随机区间
    - 两个都不设时用默认 ``(3000, 5000)``
    - 只设一个时，另一个取默认；写了但比另一个大，会自动对调

    注意这里**不读** ``PDD_MIN_REQUEST_INTERVAL_MS``——那个是老的「固定间隔」，
    留给 :func:`resolve_min_interval_ms` 和显式传参的场景（例如测试传 0 关掉节流）。
    """
    lo_raw = (os.getenv("PDD_REQUEST_DELAY_MIN_MS") or "").strip()
    hi_raw = (os.getenv("PDD_REQUEST_DELAY_MAX_MS") or "").strip()
    if not lo_raw and not hi_raw:
        return default
    try:
        lo = int(lo_raw) if lo_raw else default[0]
        hi = int(hi_raw) if hi_raw else default[1]
    except ValueError:
        return default
    lo = max(lo, 0)
    hi = max(hi, 0)
    if hi < lo:
        lo, hi = hi, lo
    return lo, hi


def resolve_min_interval_ms(default: int = DEFAULT_MIN_INTERVAL_MS) -> int:
    """读 ``PDD_MIN_REQUEST_INTERVAL_MS``，非法值（非数字/负数）回退默认。

    ``0`` 是合法值，表示关闭节流（调试单接口时用）。
    """
    raw = (os.getenv("PDD_MIN_REQUEST_INTERVAL_MS") or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(value, 0)


class PddSessionExpiredError(Exception):
    """登录态失效（HTTP 302 跳登录 / 业务码表明未登录）。"""

    def __init__(self, message: str, *, code: Any = None, body: dict | None = None):
        super().__init__(message)
        self.code = code
        self.body = body or {}


class PddApiError(Exception):
    """拼多多接口业务失败（HTTP 可能仍是 200）。"""

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        body: dict | None = None,
        status_code: int | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.body = body or {}
        self.status_code = status_code


class PddRateLimited(PddApiError):
    """被频率风控拦下（``54001`` / 「操作太过频繁」/「网络繁忙」）。

    这类错误**没有产生业务副作用**，所以可以安全重试——这是把它单独拆成一个
    异常类型的原因：``api_post`` 只对这类错误做退避重试，对 ``4000000`` 之类的
    参数错误绝不重试（重试只会把同一个错打更多次）。
    """


# 触发退避重试的错误码 / 文案特征（实测于列表、提交单详情等接口）。
RATE_LIMIT_CODES = frozenset({54001})
RATE_LIMIT_HINTS = ("操作太过频繁", "网络繁忙", "请稍后再试", "频繁操作")

# 默认退避序列（毫秒）：第一次 2s，第二次 5s，第三次 12s。
DEFAULT_RETRY_BACKOFF_MS = (2000, 5000, 12000)


class PddClient:
    """拼多多商家后台轻量客户端：Session + 通用 API 调用。

    典型用法::

        client = PddClient()
        client.load_session()                       # 读 .pdd_session.json
        client.set_anti_content("...")              # 需要 anti-content 的接口
        data = client.api_post("/API_PATH", json_body={"a": 1})

    注意
    ----
    - 具体业务接口（上架 / 商品列表 / 素材上传）**不写死在本层**，由
      ``pdd.publish`` 之类的子模块按抓包结果实现，本层只负责「登录态 + 传输」。
    - 每次请求后记录时间戳，用于实现最小间隔节流。
    """

    def __init__(
        self,
        domain: str = DEFAULT_DOMAIN,
        api_base: str = DEFAULT_API_BASE,
        timeout: float = 30,
        min_interval_ms: int | None = None,
        *,
        delay_range_ms: tuple[int, int] | None = None,
        account: str | None = None,
        session_path: str | Path | None = None,
        auto_persist: bool = True,
        persist_debounce_ms: int | None = None,
    ) -> None:
        """构造客户端。

        :param account: 多账号别名（例如 ``"哇爱-旗舰店"``）。给了它就绑定
            ``pdd/.pdd_sessions/<别名>.json``，并且每次 Cookie 变化自动回写。
            省略时读环境变量 ``PDD_ACCOUNT``。
        :param session_path: 显式指定单账号 Session 文件（兼容旧用法）。
            ``account`` 优先于它。
        :param auto_persist: 是否在每次响应后把变化的 Cookie 落盘。
            批量跑批建议保持默认 True——这是「Cookie 实时保存」的核心。
        """
        self.domain = domain
        self.api_base = api_base.rstrip("/")
        self.timeout = timeout
        self.min_interval_ms = (
            resolve_min_interval_ms() if min_interval_ms is None else int(min_interval_ms)
        )
        # 每次请求之间的实际等待时长在 [delay_min_ms, delay_max_ms] 里随机取。
        # 优先级：显式 delay_range_ms > 显式 min_interval_ms（测试传 0 关节流）
        #         > 环境变量 > 默认 3000~5000
        if delay_range_ms is not None:
            lo, hi = int(delay_range_ms[0]), int(delay_range_ms[1])
            self.delay_min_ms, self.delay_max_ms = (lo, hi) if lo <= hi else (hi, lo)
        elif min_interval_ms is not None:
            self.delay_min_ms = self.delay_max_ms = int(min_interval_ms)
        else:
            self.delay_min_ms, self.delay_max_ms = resolve_delay_range_ms()
        self.session = requests.Session()
        # token：备份自 Cookie ``PASS_ID``，用于脱敏打印（日志里不出现完整值）。
        self._token: str | None = None
        # anti-content：拼多多反爬头，由调用方注入；缺省不发该头。
        self._anti_content: str | None = None
        # 与 anti-content 配对的附加头（x-visit-time / referer），见 apply_anti_content。
        self._anti_headers: dict[str, str] = {}
        # anti-content 来源：cdp 为旧的浏览器采集；local 为 pdd-anti-content
        # 生成器（进程内 Node worker 或 PDD_ANTI_SERVICE_URL HTTP 服务）。
        # 上传取签时会临时切到 local，其它接口保持原行为。
        self._anti_mode = "cdp"
        # 上一次请求的时间戳（毫秒），用于节流。
        self._last_request_ms: int = 0

        # ---------------- 多账号 / 实时落盘 ----------------
        # 账号别名统一经 ``AccountStore`` 归一化，这里保留调用方原文用于展示。
        explicit = (account or "").strip() or None
        alias = explicit or (os.getenv("PDD_ACCOUNT") or "").strip() or None
        self.account: str | None = None
        # 仓库对象延迟创建：只在真的需要读写账号文件时才 import，
        # 避免 ``client`` ↔ ``session.import_cookies`` 的循环导入。
        self._store: Any = None
        self.session_path: Path | None = None
        # 绑定规则：显式 account 一定绑定；只有环境变量账号时，如果调用方另外
        # 显式给了 session_path，就以文件为准——否则 ``ensure_login(session_path=X)``
        # 会被 PDD_ACCOUNT 悄悄带偏，把状态写到另一个账号的文件里。
        if alias and (explicit is not None or session_path is None):
            from .session.store import AccountStore, normalize_alias

            self._store = AccountStore()
            self.account = normalize_alias(alias)
            self.session_path = self._store.path_for(self.account)
        elif session_path is not None:
            self.session_path = Path(session_path)

        self.auto_persist = bool(auto_persist)
        self.persist_debounce_ms = (
            resolve_persist_debounce_ms()
            if persist_debounce_ms is None
            else max(int(persist_debounce_ms), 0)
        )
        # 落盘状态观测字段（排查「Cookie 到底有没有在刷新」时直接看这三个）：
        self.persist_count = 0          # 累计成功落盘次数
        self.persist_error: str | None = None  # 最近一次落盘失败原因（不抛异常）
        self._persist_fingerprint: str | None = None  # 最近一次落盘时的 Cookie 指纹
        self._pending_persist = False   # 因防抖被推迟的待写标记
        self._last_persist_ms = 0
        # 索引里 ``checked_at`` / ``status`` 的刷新节流（避免每请求都写 accounts.json）。
        self._last_checked_ms = 0
        self._status_marked: str | None = None  # 最近一次写进索引的状态
        # 最近一次「登录态失效」的原因文案（None 表示目前没发现失效）。
        self.last_error: str | None = None

        # 限流退避：拼多多的列表/详情类接口连打会回「操作太过频繁」「网络繁忙」，
        # 这些错误没有副作用，按退避序列重试即可（见 _with_retry）。
        self.retry_backoff_ms = resolve_retry_backoff_ms()
        self.rate_limit_hits = 0
        # 网络层重试计数（SSL EOF / 连接重置），排查「跑批为什么慢」时有用。
        self.network_retry_hits = 0
        self.last_network_error: str | None = None

    @property
    def session_target(self) -> Path:
        """当前生效的 Session 文件路径（未绑定则回退默认单账号路径）。"""
        return self.session_path or DEFAULT_SESSION_PATH

    # ------------------------------------------------------------------ 登录态

    @property
    def token(self) -> str | None:
        """优先 Session 文件里的 ``token``，否则回退 Cookie ``PASS_ID``。"""
        if self._token:
            return self._token
        return self.session.cookies.get(TOKEN_COOKIE_NAME)

    def save_session(
        self,
        path: str | Path | None = None,
        *,
        status: str | None = None,
        error: str | None = None,
    ) -> Path:
        """把当前 Cookie 写到 JSON（等同凭证，已被 gitignore，勿提交）。

        路径优先级：显式 ``path`` → 构造函数给的 ``account`` 对应文件 →
        构造函数的 ``session_path`` → ``DEFAULT_SESSION_PATH``。

        绑定了账号时走 ``AccountStore.write_payload``：除了写 Cookie，
        还会刷新 ``accounts.json`` 里的脱敏摘要 / revision / 更新时间，
        这样 ``python -m pdd session list`` 能立刻看到「哪个号刚刷新过」。

        :param status: 可选，一并更新索引里的状态（``expired`` 时传它）。
        :param error: 可选，一并写入失效原因。
        """
        cookies = [
            {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain or "",
                "path": cookie.path or "/",
                # requests 用 None 表示会话 Cookie；保存已有期限供下次加载判断。
                **({"expires": cookie.expires} if cookie.expires is not None else {}),
                **({"secure": True} if cookie.secure else {}),
            }
            for cookie in self.session.cookies
        ]
        payload = {
            "domain": self.domain,
            "api_base": self.api_base,
            "token": self.token,
            "cookies": cookies,
        }

        if path is None and self._store is not None and self.account:
            # 防「把好 Session 写坏」：真机上踩过一次——某个只带 api_uid 的请求
            # 之后落盘，把 15 个 Cookie 的登录态覆盖成 1 个，后续全报 43001。
            # 规则：磁盘上原本有 ≥3 个 Cookie，而内存里少了一大半，就拒绝覆盖。
            if self._would_shrink_session(cookies):
                self.persist_error = (
                    "拒绝落盘：内存 Cookie 数明显少于磁盘（疑似 jar 被清空），"
                    f"磁盘={self._disk_cookie_count()} 内存={len(cookies)}"
                )
                return self.session_target
            meta = self._store.write_payload(

                self.account,
                payload,
                status=status,
                error=error,
                # status=active 表示「刚确认这个号能用」，顺手刷新 checked_at；
                # status=expired 时不刷新，别把失效时刻记成「探活成功」。
                checked=(status == "active"),
            )
            return Path(meta.session_file)

        target = Path(path) if path is not None else self.session_target
        # 原子写：进程被 kill 时不会留下半截 JSON（详见 pdd/session/store.py）。
        from .session.store import write_json_atomic

        if status is not None:
            payload["status"] = status
        if error is not None:
            payload["last_error"] = error
        write_json_atomic(target, payload)
        return target

    def load_session(self, path: str | Path | None = None) -> None:
        """从 JSON 恢复登录态；文件不存在时抛出 ``FileNotFoundError``。"""
        target = Path(path) if path is not None else self.session_target
        if not target.is_file():
            raise FileNotFoundError(
                f"session file not found: {target}。"
                "请先: python -m pdd session import-cookie --cookie '...'"
            )
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.domain = payload.get("domain") or self.domain
        self.api_base = (payload.get("api_base") or self.api_base).rstrip("/")
        self._token = payload.get("token")

        self.session.cookies.clear()
        for item in payload.get("cookies") or []:
            # Chrome 将会话 Cookie 的到期时间记作 -1。传给 CookieJar 时恢复为 None。
            expiry = item.get("expires")
            self.session.cookies.set(
                item["name"],
                item["value"],
                domain=item.get("domain") or self.domain,
                path=item.get("path") or "/",
                secure=bool(item.get("secure")),
                expires=int(expiry) if isinstance(expiry, (int, float)) and expiry > 0 else None,
            )
        if not self.session.cookies and not self._token:
            raise ValueError(f"session file has no cookies/token: {target}")
        # 记下刚加载时的指纹：否则第一次请求后的落盘判断会把「没变化」当成变化。
        self._persist_fingerprint = self._cookie_fingerprint()

    def clear_session(self, path: str | Path | None = None) -> None:
        """清空内存登录态，并删除 Session 文件（若存在）。"""
        self.session.cookies.clear()
        self._token = None
        self._persist_fingerprint = None
        target = Path(path) if path is not None else self.session_target
        if target.is_file():
            target.unlink()

    # ------------------------------------------------------------ 实时落盘

    def _cookie_fingerprint(self) -> str:
        """当前 Cookie 罐的指纹（name+value 排序后 SHA-1）。"""
        from .session.store import cookie_fingerprint

        return cookie_fingerprint(
            [{"name": c.name, "value": c.value} for c in self.session.cookies]
        )

    def _disk_cookie_count(self) -> int:
        """磁盘上该账号当前有多少条 Cookie（读不到算 0=不做保护）。"""
        if self._store is None or not self.account:
            return 0
        try:
            payload = self._store.load_payload(self.account)
        except (OSError, ValueError, FileNotFoundError):
            return 0
        return len(payload.get("cookies") or [])

    def _would_shrink_session(self, new_cookies: list[dict[str, Any]]) -> bool:
        """判断这次落盘是否会把 Session「写瘦」（真机上踩过的坑）。

        条件：磁盘原有 ≥3 条，且新的一定比原来少一半以上。
        为什么门槛定这么宽：正常登录态刷新不会一次掉一大半；
        而「jar 被清空后只回写了一个 api_uid」正是这个特征。
        """
        disk = self._disk_cookie_count()
        if disk < 3:
            return False
        return len(new_cookies) < max(2, disk // 2)

    def _maybe_persist(self) -> None:
        """每次请求结束后调用：Cookie 变了就落盘，没变不做任何 IO。"""
        if not self.auto_persist:
            return
        fingerprint = self._cookie_fingerprint()
        if fingerprint == self._persist_fingerprint:
            return
        if self.persist_debounce_ms > 0:
            elapsed = now_ms() - self._last_persist_ms
            if elapsed < self.persist_debounce_ms:
                # 防抖窗口内：先记 pending，等下一次请求或 flush() 再写。
                self._pending_persist = True
                return
        self._do_persist(fingerprint)

    def _do_persist(self, fingerprint: str | None = None) -> None:
        """真正执行落盘；失败只记 ``persist_error``，绝不打断业务请求。

        为什么不抛异常：Cookie 落盘失败（磁盘满 / 目录只读）不代表本次请求失败，
        内存里的登录态还能继续用；把异常抛出去会让一次正常上架莫名其妙中断。
        """
        try:
            self.save_session()
        except Exception as exc:  # noqa: BLE001 — 落盘是旁路能力，不能影响主流程
            self.persist_error = f"{type(exc).__name__}: {exc}"
            return
        self.persist_error = None
        self._persist_fingerprint = fingerprint or self._cookie_fingerprint()
        self._last_persist_ms = now_ms()
        self._pending_persist = False
        self.persist_count += 1

    def flush(self) -> bool:
        """强制把当前 Cookie 落盘（例如跑批收尾、或防抖窗口内的待写内容）。

        返回是否真的写了文件；无需关心返回值，跑批场景直接调用即可。
        """
        fingerprint = self._cookie_fingerprint()
        if not self._pending_persist and fingerprint == self._persist_fingerprint:
            return False
        self._do_persist(fingerprint)
        return self.persist_error is None

    def refresh_from_store(self) -> bool:
        """从磁盘重读 Session（守护进程刚写完新 Cookie 时，业务侧热加载用）。

        带 ``account`` 的客户端建议在长循环里每轮调一次：如果文件指纹已经变了，
        说明别处（浏览器同步 / 另一个进程）刷新了登录态，直接用最新的。
        """
        if self._store is None or not self.account:
            return False
        path = self.session_path
        if path is None or not path.is_file():
            return False
        try:
            self.load_session(path)
        except (OSError, ValueError, KeyError):
            return False
        return True

    # ------------------------------------------------------- 登录态状态标记

    def _touch_checked(self) -> None:
        """请求成功时刷新索引里的 ``checked_at`` / ``status=active``（带节流）。

        状态从别的值变成 ``active`` 时顺手把 Session 文件也刷新一次，
        保证「文件里写的状态」和「索引里写的状态」不会长期打架
        （排查时经常有人直接 cat 那个 json）。
        """
        if self._store is None or not self.account:
            return
        now = now_ms()
        if self._status_marked == "active" and (
            now - self._last_checked_ms < DEFAULT_CHECKED_REFRESH_MS
        ):
            return
        if self._status_marked != "active":
            # 低频路径（只在 expired/unknown → active 时走），多一次落盘可以接受。
            try:
                self.save_session(status="active")
            except Exception:  # noqa: BLE001 — 旁路能力
                pass
            self._status_marked = "active"
            self._last_checked_ms = now
            return
        try:
            self._store.update_meta(
                self.account,
                status="active",
                last_error="",
                checked_at=_now_iso(),
            )
        except OSError:
            return
        self._last_checked_ms = now

    def _note_expired(self, message: str) -> None:
        """明确判定登录态失效时，把状态写进索引，方便 ``session list`` 一眼看出。"""
        self.last_error = message
        if self._store is None or not self.account:
            return
        if self._status_marked == "expired":
            return
        # 一处写全：Cookie + status + last_error 同时落盘（write_payload 内加锁）。
        try:
            self.save_session(status="expired", error=message[:500])
        except Exception:  # noqa: BLE001 — 旁路能力，失败不影响把异常抛给调用方
            pass
        self._status_marked = "expired"


    def get_cookie(self, name: str) -> str | None:
        """按名字取 Cookie 值（调试/拼参数用，例如 ``api_uid``）。"""
        return self.session.cookies.get(name)

    # --------------------------------------------------------------- 反爬头注入

    def set_anti_content(self, value: str | None) -> None:
        """注入 ``anti-content`` 头。

        该值由拼多多前端 JS 生成，形态像一串被混淆过的密文。生成方式待抓包/
        反混淆后补 ``pdd/anti_content.py``；本方法只做「注入 + 清理」，让上层
        业务代码不必关心它是怎么来的。
        """
        self._anti_content = value or None

    def clear_anti_content(self) -> None:
        self._anti_content = None

    def apply_anti_content(self, anti: Any) -> None:
        """注入 ``pdd.anti_content.AntiContent`` 三元组。

        与 ``set_anti_content`` 的区别：除了密文，还把**配对的**
        ``x-visit-time`` 和 ``referer`` 一并挂到客户端上，后续请求自动带齐。
        实测三者缺一或错配，接口返回 ``48143 非法请求``。

        用 duck typing（只看 ``value`` / ``visit_time`` / ``referer``）而不是
        导入 ``AntiContent`` 类型，避免 ``client`` 与 ``anti_content`` 循环依赖。
        """
        # 先清掉上一份 anti-content 带来的配对头，避免切换生成方式时把
        # 旧的 x-visit-time / user-agent 残留到新密文上（两者不匹配会报 48143）。
        self.clear_anti_content()
        self._anti_headers.clear()
        if anti is None:
            return
        self._anti_content = anti.value
        if getattr(anti, "visit_time", None):
            self._anti_headers["x-visit-time"] = str(anti.visit_time)
        if getattr(anti, "referer", None):
            self._anti_headers["referer"] = str(anti.referer)
        for key, value in (getattr(anti, "extra_headers", None) or {}).items():
            self._anti_headers[str(key)] = str(value)

    # ---------------------------------------------------------------- 请求封装

    def ensure_anti(self, cdp_url: str | None = None, *, force: bool = False, ttl_ms: int | None = None) -> Any:
        """确保拿到可用的 ``anti-content`` 并注入（缓存新鲜则不重新采集）。

        被风控的查询类接口（商品列表 / 素材中心 / 上下架）在调用前先来这一下；
        主上架链路（create_new → edit → submit）不需要它。
        图片上传取签在 ``_local_anti_context`` 中把来源切到本地生成器，
        其它场景仍走 CDP 采集/缓存。
        """
        if getattr(self, "_anti_mode", "cdp") == "local":
            from .anti_content import generate_anti_content

            anti = generate_anti_content()
        else:
            from .anti_content import DEFAULT_ANTI_TTL_MS, ensure_anti_content

            anti = ensure_anti_content(
                cdp_url,
                ttl_ms=DEFAULT_ANTI_TTL_MS if ttl_ms is None else ttl_ms,
                force_refresh=force,
            )
        self.apply_anti_content(anti)
        return anti

    @contextmanager
    def _local_anti_context(self):
        """在图片取签期间临时使用 ``pdd-anti-content`` 生成器。

        生成器默认是进程内 Node worker；设置 ``PDD_ANTI_SERVICE_URL`` 后
        由 ``generate_anti_content`` 改走 HTTP 服务。一个客户端可能同时承担
        上架查询、提交等其它接口，那些链路仍保持原来的 CDP 来源；这里保存/
        恢复 ``_anti_mode``，并让取签内部重试继续走同一来源，不重新拉起浏览器。
        """
        previous = getattr(self, "_anti_mode", "cdp")
        self._anti_mode = "local"
        try:
            yield
        finally:
            self._anti_mode = previous

    def _throttle(self) -> None:
        """在两次请求之间插入**随机**等待。

        固定节奏的请求序列太像脚本，容易被风控盯上。这里每次从
        ``[delay_min_ms, delay_max_ms]`` 里取一个值（默认 3000~5000ms），
        再减去距上次请求已经过去的时间——所以只补差额，不会叠加成双倍等待。

        第一次请求 ``_last_request_ms`` 还是 0，``elapsed`` 会是个很大的数，
        因此不会白等一轮。

        **可选共享闸门**：详情图 ``file_id`` 并发登记时，多个独立 Session
        会在启动前挂上 ``_request_gate``。此时所有线程（含主客户端）共享同
        一个起跑节拍，避免每个客户端各自等 3~5 秒导致平台看到的请求频率
        成倍上升。未挂载时行为与原来完全一致。
        """
        gate = getattr(self, "_request_gate", None)
        if gate is not None:
            gate.wait()
            return
        if self.delay_max_ms <= 0:
            return
        target_ms = random.randint(self.delay_min_ms, self.delay_max_ms)
        elapsed_ms = now_ms() - self._last_request_ms
        wait_ms = target_ms - elapsed_ms
        if wait_ms > 0:
            time.sleep(wait_ms / 1000)

    def _default_headers(self, *, referer: str | None = None) -> dict[str, str]:
        """对齐浏览器抓包的默认请求头。

        知识点：
        - ``origin`` + ``referer`` 让服务端认为请求来自后台页面而不是外部脚本；
        - ``anti-content`` 仅在已注入时才带，避免发空串被判为伪造；
        - ``x-requested-with`` 表示 XHR，部分网关按它区分页面与接口。
        """
        origin = f"https://{self.domain}"
        headers = {
            "accept": "application/json, text/plain, */*",
            "accept-language": "zh-CN,zh;q=0.9",
            "content-type": "application/json",
            "origin": origin,
            "referer": referer or DEFAULT_REFERER,
            "user-agent": DEFAULT_USER_AGENT,
            "x-requested-with": "XMLHttpRequest",
        }
        if self._anti_content:
            headers["anti-content"] = self._anti_content
        # 配对头：只有注入了 anti-content 才带，避免裸跑时出现半套头。
        if self._anti_content and self._anti_headers:
            headers.update(self._anti_headers)
        return headers

    def _url(self, path: str) -> str:
        """拼绝对 URL：允许调用方直接传完整 URL（便于排查其他域名接口）。"""
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return f"{self.api_base}/{path.lstrip('/')}"

    def request(
        self,
        method: str,
        path: str,
        *,
        referer: str | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """底层请求：节流 → 拼头 → 发出 → 记录时间戳。

        返回原始 ``Response``，需要状态码 / 响应头时用它；业务调用建议用
        ``api_get`` / ``api_post``（已做 JSON 解析与业务码校验）。
        """
        self._throttle()
        headers = self._default_headers(referer=referer)
        # 合并调用方头：值为 None 表示「删掉默认头」。
        # 用途：multipart 上传时默认的 ``content-type: application/json`` 必须去掉，
        # 否则 requests 不会自己生成 multipart boundary，服务端会收到损坏的 body。
        for key, value in (kwargs.pop("headers", None) or {}).items():
            if value is None:
                headers.pop(key, None)
            else:
                headers[key] = value
        # 默认不跟随重定向：拼多多未登录时常用 302 跳登录页，
        # 跟随后只能拿到 HTML，丢失「被重定向」这个判定证据。
        kwargs.setdefault("allow_redirects", False)
        try:
            resp = self.session.request(
                method.upper(),
                self._url(path),
                headers=headers,
                timeout=kwargs.pop("timeout", self.timeout),
                **kwargs,
            )
        finally:
            # 无论成功失败都记时间，避免异常分支绕过节流连打。
            self._last_request_ms = now_ms()
            # 关键：响应里的 Set-Cookie 已经进了 Cookie 罐，这里判断指纹是否变化，
            # 变了立刻原子落盘。这是「Cookie 实时保存更新」的落地点。
            self._maybe_persist()
        return resp

    def api_get(self, path: str, *, params: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        """GET 并解析 JSON；业务失败抛异常（限流会自动退避重试）。"""

        def _do() -> Any:
            resp = self.request("GET", path, params=params, **kwargs)
            return self.parse_response(resp)

        return self._with_retry(_do)

    def api_post(
        self,
        path: str,
        *,
        json_body: Any = None,
        data: Any = None,
        **kwargs: Any,
    ) -> Any:
        """POST 并解析 JSON（限流会自动退避重试）。

        ``json_body`` 走 ``requests`` 的 ``json=`` 编码；个别接口要求精确的
        ``content-length``（与抓包一致）时，自行 ``json.dumps(..., separators=(",", ":"))``
        后传 ``data=``（bytes 或 str）。

        重试只针对限流（:class:`PddRateLimited`）：参数错误重试没有意义，
        业务失败重试还可能重复提交。
        """
        if json_body is not None and data is None:
            kwargs["json"] = json_body
        elif data is not None:
            kwargs["data"] = data

        def _do() -> Any:
            resp = self.request("POST", path, **kwargs)
            return self.parse_response(resp)

        return self._with_retry(_do)

    def _with_retry(self, func: Any) -> Any:
        """执行 ``func``，遇到限流或瞬时网络错误按 ``retry_backoff_ms`` 退避重试。

        两类失败会重试：

        1. :class:`PddRateLimited`——``54001`` / 「操作太过频繁」/「网络繁忙」，
           没有业务副作用；
        2. ``requests`` 的连接层异常（SSL EOF、连接重置、读超时）。
           实测拼多多会在短时间高频访问后直接断 TLS 连接，
           表现为 ``SSLError: UNEXPECTED_EOF_WHILE_READING``，隔几秒重试就能过。

        每次重试前，如果当前挂着 anti-content，会**强制重新采集一份**：
        限流有两种成因——频率太高，或手上这份凭证已过期/被消耗；只等时间不换
        凭证，第二种情况永远过不去。
        """
        waits = (0,) + tuple(self.retry_backoff_ms)
        last_error: Exception | None = None
        for index, wait_ms in enumerate(waits):
            if wait_ms:
                time.sleep(wait_ms / 1000)
            if index > 0 and not getattr(self, "_disable_anti_refresh", False):
                # 限流有两种成因：**频率太高**，或**手上这份凭证已过期 / 从未拿到**。
                # 之前这里写成 `if index > 0 and self._anti_content:`——只在已经挂了
                # 凭证时才刷新。于是「从来没注入过 anti-content」的调用方（比如上架
                # 编排里的规格名/属性模板查询）每次都拿着 None 去撞 40002，重试再多次
                # 也过不去（2026-12-05 真机踩到，白等 135 秒）。
                # 现在改成：首次重试时无论有没有都采一次（已有时强制刷新）。
                # 详情图 file_id 并发登记的工作线程会设置 _disable_anti_refresh，
                # 避免多线程同时驱动 CDP 采集 anti-content；它们沿用快照请求头。
                try:
                    self.ensure_anti(force=bool(self._anti_content))
                except Exception:  # noqa: BLE001 — 采集失败就用手上这份再试
                    pass
            try:
                return func()
            except PddRateLimited as exc:
                last_error = exc
                self.rate_limit_hits += 1
                if index == len(waits) - 1:
                    raise
            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
                requests.exceptions.ChunkedEncodingError,
            ) as exc:
                # SSL EOF / 连接重置都在 ConnectionError 之下。
                last_error = exc
                self.network_retry_hits += 1
                self.last_network_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                if index == len(waits) - 1:
                    raise PddApiError(
                        f"网络层失败（已重试 {len(waits) - 1} 次）：{self.last_network_error}",
                        body={},
                    ) from exc
        if last_error is not None:  # pragma: no cover - 理论上到不了
            raise last_error
        raise PddApiError("重试逻辑异常：未执行任何请求")




    # ------------------------------------------------------------ 响应校验

    def parse_response(self, resp: requests.Response) -> Any:
        """把 ``Response`` 转成 JSON，并按拼多多的成功约定判定。

        判定顺序（先证据、后推断）：
        1. HTTP 状态码非 2xx / 3xx：直接报错；
        2. 3xx 或最终落在登录页：视为登录态失效；
        3. 响应不是 JSON（HTML 登录页 / 风控页）：视为登录态失效；
        4. ``success is False`` 或 ``error_code`` 不在成功集合：业务失败。
        """
        status = resp.status_code
        if 300 <= status < 400:
            message = (
                f"被重定向（多为未登录/page 跳转）: status={status} "
                f"location={resp.headers.get('location')}"
            )
            self._note_expired(message)
            raise PddSessionExpiredError(message, code=status)
        if status >= 400:
            raise PddApiError(
                f"HTTP {status} {resp.reason}",
                code=status,
                status_code=status,
                body=_try_json(resp),
            )

        body = _try_json(resp)
        if body is None:
            # 拿不到 JSON：拼多多风控/未登录时返回 HTML，不静默当成功。
            message = "响应不是 JSON（疑似登录页或风控页），请重新导入 Cookie"
            self._note_expired(message)
            raise PddSessionExpiredError(message, code=status)
        if isinstance(body, dict):
            if body.get("success") is False:
                message = (
                    f"接口返回 success=false: "
                    f"{body.get('error_msg') or body.get('errorMsg') or body.get('msg') or ''}"
                )
                code = body.get("error_code")
                if _looks_rate_limited(code, message):
                    raise PddRateLimited(message, code=code, body=body, status_code=status)
                raise PddApiError(
                    message,
                    code=code,
                    body=body,
                    status_code=status,
                )
            error_code = body.get("error_code")
            if error_code is not None and error_code not in SUCCESS_ERROR_CODES:
                message = (
                    f"接口返回 error_code={error_code}: "
                    f"{body.get('error_msg') or body.get('errorMsg') or ''}"
                )
                if _looks_rate_limited(error_code, message):
                    raise PddRateLimited(
                        message, code=error_code, body=body, status_code=status
                    )
                raise PddApiError(
                    message,
                    code=error_code,
                    body=body,
                    status_code=status,
                )

        # 走到这里说明业务码正常：顺便在索引里记一笔「这个号今天确实还能用」。
        self.last_error = None
        self._touch_checked()
        return body


def _try_json(resp: requests.Response) -> Any | None:
    """尽力解析 JSON；失败返回 ``None``（交由调用方按场景判定）。"""
    try:
        return resp.json()
    except ValueError:
        return None
