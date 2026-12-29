"""营销域实时风控适配器（只服务利润采集）。

为什么单独做这一层：
- ``PddClient.ensure_anti()`` 的本地生成器面向 mms 页面，直接请求
  ``yingxiao.pinduoduo.com`` 时会返回 54001（verifyAuthToken）；
- 营销页前端发请求前会自行生成一份新鲜的 ``anti-content``，并把同一字符串
  放进 POST 请求体的 ``crawlerInfo``。实测用营销页真实生成且尚未发出的凭证，
  配合营销子域 Cookie 和页面实际请求头，项目现有的 :class:`PddClient` 可以
  成功拿到列表数据；
- 通用客户端属于公共方法，本模块不修改它，只在业务层通过 CDP 附着同一已
  登录 Chrome：先注入磁盘 Session，再打开营销页；需要凭证时拦截页面自身
  即将发出的列表 XHR，在它离开浏览器前取走请求头并中止，随后由 ``requests``
  （PddClient）立即发出。这样既利用网站自己的风控逻辑，也保留客户端的连接
  复用、Cookie 回写和响应校验。
- 若账号只有 mms 登录态，营销页会短暂经过 mms 的自动 SSO 桥接页换取
  ``SUB_PASS_ID``；这不是未登录，适配器在同一标签页内等它跳回营销域后再
  截获凭证，并把补齐的营销子域 Cookie 回写 Session，供后续任务直接复用。

默认每个营销请求都刷新一次页面并截获全新凭证：实测同一凭证连续请求在报表接口
会偶发返回 ``mikasaErrorCode=12 / 系统校验参数异常``，逐请求刷新后多接口采集
稳定成功。确实需要吞吐时可由调用方显式设置 ``auth_ttl_seconds`` 开启短暂复用；
遇到 54001、疑似风控业务码 12 或网络异常会立即丢弃旧凭证并按客户端退避序列重试。
另外，营销与商品入口的所有真实平台请求尝试都经过同一个进程级节流闸门：进程内
首次请求立即执行，此后（翻页、切换数据源、失败重试、重新截获浏览器凭证，甚至
相邻任务新建适配器后的请求）在进入下一轮请求前随机等待 10–20 秒。这样正常翻页
不会紧贴上一页，重试或任务切换也不会绕过等待。日志只记录长度、序号和耗时，
不记录 Cookie、anti-content、crawlerInfo 的原值。
"""

# contextmanager：标准库，把持锁、等待与请求执行组成一个不可绕过的节流区间。
from contextlib import contextmanager
# dataclasses：用不可变数据类保存一次浏览器凭证，避免请求中途被改写。
from dataclasses import dataclass
# random：标准库，在配置的上下界内随机选择请求间隔，避免固定的机械节拍。
from random import uniform
# threading：标准库互斥锁；让并行任务也按顺序经过同一个进程级节流闸门。
from threading import Lock
# time：用 monotonic 计算凭证年龄、sleep 做失败退避与请求节流。
from time import monotonic, sleep
# typing：标准库类型标注。
from typing import Any, Dict, Iterator, Mapping, Optional
# urllib.parse：标准库 URL 解析；解析页面地址和 SSO 的 redirectUrl，
# 只允许从 mms 自动换票跳回营销域，避免把其他登录页误当成可继续等待的中间态。
from urllib.parse import parse_qs, urlsplit

# requests：只引用其异常类型，不直接发请求；真正请求仍由 PddClient.session 发。
import requests

# PddApiError / PddRateLimited：与项目客户端保持同一业务异常语义。
from pdd.client import PddApiError, PddRateLimited
# AntiContent：复用项目统一的 anti-content 注入形状，不新增公共 API。
from pdd.anti_content import AntiContent
# filter_pdd_cookies：只把 pinduoduo.com 域的浏览器 Cookie 回写到采集客户端。
from pdd.session.import_cookies import filter_pdd_cookies
# get_logger：复用仓库统一运行日志，便于 Worker 回传排障步骤。
from taskhub_core.runlog import get_logger

from .collectors import (
    PRODUCT_DETAIL_ROUTE,
    PRODUCT_ORIGIN,
    PROMOTION_REFERER,
)
from .spider_font import SpiderFontDecoder, SpiderFontError

LOGGER = get_logger("pdd_crawler")
PROMOTION_LIST_ROUTE = "/mms-gateway/venus/api/goods/promotion/v3/list"
PROMOTION_LIST_PATTERN = "**" + PROMOTION_LIST_ROUTE + "*"
# 商品总成交接口属于 mms 的 sydney 域，风控凭证和动态字体都由该页面自己的
# 前端请求产生；路由与字体响应同时截获，确保用同一份页面的反爬上下文。
PRODUCT_DETAIL_PATTERN = "**" + PRODUCT_DETAIL_ROUTE + "*"
PRODUCT_PAGE_URL = "https://mms.pinduoduo.com/sycm/goods_effect"
# 0 表示不跨请求复用凭证；调用方仍可通过构造参数显式开启短时复用。
DEFAULT_AUTH_TTL_SECONDS = 0.0
DEFAULT_CAPTURE_TIMEOUT_MS = 15000
DEFAULT_CONNECT_TIMEOUT_MS = 15000
# 相邻两次真实平台请求尝试之间的随机等待窗口（毫秒）。进程内首次请求不等待；
# 正常翻页、重试、重新截获凭证及新建适配器后的请求都计入同一个全局闸门。
DEFAULT_REQUEST_INTERVAL_MIN_MS = 10000
DEFAULT_REQUEST_INTERVAL_MAX_MS = 20000


class _PlatformRequestGate:
    """pdd_crawler 进程内唯一的平台请求闸门。

    为什么不能把计数放在 ``BrowserMarketingClient`` 实例上：恩零 每个单元任务
    都会新建适配器，实例内节流会把下一任务的首次请求误当成全局首次而立即发送；
    并行单元也可能同时醒来请求同一账号。这里用互斥锁串行化所有适配器的真实请求
    尝试，锁覆盖「随机等待 + 截获凭证 + HTTP 请求/解析」，所以后一个请求总是等
    前一个尝试结束并睡满自己的随机间隔后才开始。锁只在单个 Python 进程内生效，
    跨进程的设备调度由各自进程独立计时。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._attempts = 0

    @contextmanager
    def hold(self, *, min_interval_ms: int, max_interval_ms: int) -> Iterator[None]:
        """取得唯一请求槽位；首次立即执行，此后随机等待并全程持锁。"""

        with self._lock:
            if self._attempts > 0 and max_interval_ms > 0:
                wait_ms = uniform(min_interval_ms, max_interval_ms)
                if wait_ms > 0:
                    LOGGER.info("步骤:采集请求节流 等待=%.1fs", wait_ms / 1000.0)
                    sleep(wait_ms / 1000.0)
            # 在真正进入凭证截获/HTTP 尝试前计数；即使本次随后失败，也占用了一个
            # 请求槽位，下一次尝试必须重新等待，不能让异常分支绕过节流。
            self._attempts += 1
            yield


# 模块导入即创建；同一 Python 进程内所有 BrowserMarketingClient 共用该对象。
_REQUEST_GATE = _PlatformRequestGate()


def _is_yingxiao_page(url: str) -> bool:
    """判断页面是否已落在有效的营销域页面（而不是任意带 redirectUrl 的地址）。"""

    parsed = urlsplit(str(url or ""))
    return (
        parsed.scheme == "https"
        and parsed.netloc.lower() == "yingxiao.pinduoduo.com"
        and not parsed.path.lower().startswith("/login")
    )


def _is_yingxiao_sso_bridge(url: str) -> bool:
    """识别 mms 到营销域的自动 SSO 中间页。

    实测只有 mms Cookie 的统一 Chrome 首次打开营销列表时，会短暂经过
    ``mms.pinduoduo.com/login/sso?...platform=yingxiao&redirectUrl=...``，
    随后浏览器自动回到营销域并写入 ``SUB_PASS_ID``/``SUB_SYSTEM_ID``。
    因此路径含 ``/login`` 不足以判定未登录；仅放行目标明确为营销域 HTTPS
    页面的 mms SSO 桥接地址，其他登录页仍立即失败。
    """

    try:
        parsed = urlsplit(str(url or ""))
        if parsed.scheme != "https" or parsed.netloc.lower() != "mms.pinduoduo.com":
            return False
        if parsed.path.rstrip("/") != "/login/sso":
            return False
        query = parse_qs(parsed.query)
        platform = (query.get("platform") or [""])[0].strip().lower()
        redirect_target = urlsplit((query.get("redirectUrl") or [""])[0].strip())
        return (
            platform == "yingxiao"
            and redirect_target.scheme == "https"
            and redirect_target.netloc.lower() == "yingxiao.pinduoduo.com"
        )
    except ValueError:
        return False


class MarketingAuthError(RuntimeError):
    """浏览器风控准备失败；消息可安全写入任务报告，不携带凭据。"""


@dataclass(frozen=True)
class _BrowserAuth:
    """一次从真实营销页截获、尚未发送的新鲜凭证。"""

    value: str
    headers: Dict[str, str]
    captured_at: float


@dataclass(frozen=True)
class _ProductAuth:
    """一次商品页截获的未发送凭证及候选动态字体解码器。

    页面可能在首条明细请求被拦截后自动重试，并在这期间加载下一份字体。
    因此不能把「稍后出现的最后一份 TTF」直接绑定到当前响应，而要保留
    首条请求发出前页面已加载的全部候选；请求返回后再按响应实际使用的
    私用区码点选择唯一能完整解码的那一份。
    """

    value: str
    headers: Dict[str, str]
    font: SpiderFontDecoder
    captured_at: float
    fonts: tuple[SpiderFontDecoder, ...] = ()


class BrowserMarketingClient:
    """通过营销页实时凭证调用 ``PddClient`` 的采集专用适配器。

    对外只暴露 ``marketing_post`` 与 ``close``；collectors 通过 duck typing 调用，
    商品入口另提供 ``product_post`` 与 ``decode_product_text``。构造时不启动
    Playwright，首次请求才连接 CDP，因此既有离线采集器测试可以继续直接使用
    PddClient 测试替身。
    """

    def __init__(
        self,
        client: Any,
        *,
        cdp_url: str,
        auth_ttl_seconds: float = DEFAULT_AUTH_TTL_SECONDS,
        connect_timeout_ms: int = DEFAULT_CONNECT_TIMEOUT_MS,
        capture_timeout_ms: int = DEFAULT_CAPTURE_TIMEOUT_MS,
        request_interval_ms: tuple[int, int] = (
            DEFAULT_REQUEST_INTERVAL_MIN_MS,
            DEFAULT_REQUEST_INTERVAL_MAX_MS,
        ),
    ) -> None:
        self.client = client
        self.cdp_url = str(cdp_url).strip()
        self.auth_ttl_seconds = max(float(auth_ttl_seconds), 0.0)
        self.connect_timeout_ms = int(connect_timeout_ms)
        self.capture_timeout_ms = int(capture_timeout_ms)
        try:
            min_interval_ms, max_interval_ms = (int(value) for value in request_interval_ms)
        except (TypeError, ValueError) as exc:
            raise ValueError("request_interval_ms 必须包含两个整数毫秒值") from exc
        if min_interval_ms < 0 or max_interval_ms < min_interval_ms:
            raise ValueError("request_interval_ms 需满足 0 <= 最小间隔 <= 最大间隔")
        # 保存已验证的上下界供每次尝试前抽签；显式传 (0, 0) 只用于离线测试，
        # 生产默认 10–20 秒。适配器不改公共 PddClient，不影响仓库其它业务。
        self.request_interval_min_ms = min_interval_ms
        self.request_interval_max_ms = max_interval_ms
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._product_page: Any = None
        self._auth: Optional[_BrowserAuth] = None
        self._product_decoder: Optional[SpiderFontDecoder] = None
        self._closed = False
        self.capture_count = 0

    def _request_slot(self) -> Any:
        """进入进程级请求闸门：覆盖凭证截获、HTTP 发送与响应解析。

        为什么等待必须在截获凭证之前且锁覆盖整个尝试：重新取凭证本身会驱动
        浏览器访问平台，若在等待前刷新或只在成功后等待，重试与重新取凭证都可能
        紧贴上一轮；持锁还保证并行任务不会各自抽到一个间隔后同时醒来发请求。
        """

        return _REQUEST_GATE.hold(
            min_interval_ms=self.request_interval_min_ms,
            max_interval_ms=self.request_interval_max_ms,
        )

    # ------------------------------------------------------------ 浏览器生命周期

    def _client_cookies_for_browser(self) -> list[dict[str, Any]]:
        """把 PddClient 的 requests CookieJar 转成 Playwright ``add_cookies`` 形状。"""

        result: list[dict[str, Any]] = []
        for cookie in self.client.session.cookies:
            if not cookie.name:
                continue
            item: dict[str, Any] = {
                "name": cookie.name,
                "value": cookie.value or "",
                "domain": cookie.domain or ".pinduoduo.com",
                "path": cookie.path or "/",
                # Playwright 用 None 表示会话 Cookie；requests 的 -1 需要转换。
                "expires": None
                if cookie.expires in (None, -1)
                else float(cookie.expires),
                "httpOnly": False,
                "secure": bool(cookie.secure),
            }
            result.append(item)
        return result

    def _connect(self) -> None:
        """附着统一自动化 Chrome；绝不再启动第二个浏览器进程。"""

        if self._closed:
            raise MarketingAuthError("营销风控适配器已关闭")
        if self._context is not None:
            return
        if not self.cdp_url:
            raise MarketingAuthError("缺少 CDP 地址，无法从营销页浏览器获取实时凭证")
        try:
            # Playwright：浏览器自动化；connect_over_cdp 只附着现有 Chrome。
            # 懒导入使离线单测无需启动浏览器或加载 Playwright。
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - 运行环境依赖缺失时给可读错误
            raise MarketingAuthError("缺少 playwright，请先安装项目运行依赖") from exc
        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.connect_over_cdp(
                self.cdp_url, timeout=self.connect_timeout_ms
            )
            if not self._browser.contexts:
                raise MarketingAuthError("自动化 Chrome 没有可用浏览器上下文")
            self._context = self._browser.contexts[0]
            cookies = self._client_cookies_for_browser()
            if cookies:
                # 先灌入本次账号的 Session，兼容 auto_login=false 直接复用磁盘登录态。
                self._context.add_cookies(cookies)
            LOGGER.info(
                "步骤:营销风控浏览器已附着 cdp=%s 注入Cookie=%d",
                self.cdp_url,
                len(cookies),
            )
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        """只关闭本适配器新建的标签并断开 CDP，不关闭整个自动化 Chrome。"""

        self._closed = True
        pages = []
        for attr in ("_page", "_product_page"):
            page = getattr(self, attr)
            setattr(self, attr, None)
            if page is not None:
                pages.append(page)
        self._page = None
        for page in pages:
            try:
                if not page.is_closed():
                    page.close()
            except Exception:  # noqa: BLE001 - 清理阶段不覆盖真正的业务结果
                pass
        # 不调用 browser.close()：connect_over_cdp 下它可能关闭共享 Chrome；
        # stop() 只停止本地 Playwright driver，连接随之释放。
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:  # noqa: BLE001
                pass
        self._playwright = None
        self._browser = None
        self._context = None
        self._auth = None
        self._product_decoder = None

    # -------------------------------------------------------------- Cookie 同步

    def _sync_cookies_to_client(self) -> None:
        """营销页首次打开后会补齐 yingxiao 子域 Cookie，立即回写客户端与磁盘。"""

        assert self._context is not None
        pdd_cookies = filter_pdd_cookies(self._context.cookies())
        if not pdd_cookies:
            raise MarketingAuthError("浏览器上下文没有拼多多 Cookie，请先完成登录")
        jar = self.client.session.cookies
        jar.clear()
        for item in pdd_cookies:
            name = str(item.get("name") or "")
            if not name:
                continue
            raw_expiry = item.get("expires")
            expiry = (
                int(raw_expiry)
                if isinstance(raw_expiry, (int, float)) and raw_expiry > 0
                else None
            )
            jar.set(
                name,
                str(item.get("value") or ""),
                domain=item.get("domain") or ".pinduoduo.com",
                path=item.get("path") or "/",
                secure=bool(item.get("secure")),
                expires=expiry,
            )
        if getattr(self.client, "auto_persist", False):
            # save_session 内部使用原子写并刷新 AccountStore 索引；失败只记录，
            # 不应让已经拿到登录 Cookie 的本次采集整体失败。
            try:
                self.client.save_session()
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("步骤:营销Cookie回写失败 error=%s", type(exc).__name__)
        names = {str(item.get("name") or "") for item in pdd_cookies}
        domains = {str(item.get("domain") or "") for item in pdd_cookies}
        LOGGER.info(
            "步骤:营销Cookie已同步 count=%d yingxiao_domain=%s sub_pass=%s",
            len(pdd_cookies),
            any("yingxiao.pinduoduo.com" in d for d in domains),
            "SUB_PASS_ID" in names,
        )

    # ---------------------------------------------------------------- 凭证截获

    def _sanitize_headers(self, raw: Mapping[str, str]) -> Dict[str, str]:
        """只保留请求特征头；Cookie/长度/Host 等由 requests 自己生成。"""

        blocked = {
            "cookie",
            "content-length",
            "host",
            "anti-content",
            "accept-encoding",
            # 浏览器实测营销 POST 不带这三项，客户端默认的 mms 值必须删除。
            "origin",
            "x-requested-with",
            "accept-language",
        }
        return {
            str(key).lower(): str(value)
            for key, value in raw.items()
            if str(key).lower() not in blocked and value is not None
        }

    def _sanitize_product_headers(self, raw: Mapping[str, str]) -> Dict[str, str]:
        """保留商品页真实请求特征；Origin/Referer 必须原样保留。

        与营销子域不同，商品接口在 mms 域，浏览器请求本身带 ``origin``。
        上一次 403 排查已确认：把 mms Origin 改成营销域、或沿用在营销重放
        中删除 Origin 的规则都不适用于本接口，因此这里单独做白名单式清理，
        只排除由 requests 根据当前连接和 CookieJar 重新生成的头。
        """

        blocked = {
            "cookie",
            "content-length",
            "host",
            "anti-content",
            "accept-encoding",
        }
        return {
            str(key).lower(): str(value)
            for key, value in raw.items()
            if str(key).lower() not in blocked and value is not None
        }

    def _capture_fresh_auth(self) -> _BrowserAuth:
        """刷新营销页并截获页面自己生成的首条列表 POST 凭证（中止实际发送）。"""

        self._connect()
        assert self._context is not None
        captured: Dict[str, Any] = {}
        page = self._page
        new_page = page is None or page.is_closed()
        if new_page:
            page = self._context.new_page()
            self._page = page

        def handle_route(route: Any) -> None:
            """Playwright 路由回调：只扣下第一条带 anti-content 的列表请求。"""

            request = route.request
            try:
                headers = {str(k).lower(): str(v) for k, v in request.headers.items()}
                anti = headers.get("anti-content") or ""
                if anti and request.method.upper() == "POST" and "headers" not in captured:
                    captured["headers"] = headers
                    captured["anti"] = anti
                    # abort 在发送到服务端前终止，因此这份凭证仍是未消费的新鲜值。
                    route.abort()
                else:
                    route.continue_()
            except Exception:  # noqa: BLE001 - 回调异常必须让页面继续，主流程用超时报错
                try:
                    route.continue_()
                except Exception:
                    pass

        page.route(PROMOTION_LIST_PATTERN, handle_route)
        started = monotonic()
        sso_bridge_seen = False
        try:
            if new_page:
                page.goto(
                    PROMOTION_REFERER,
                    wait_until="domcontentloaded",
                    timeout=self.capture_timeout_ms,
                )
            else:
                page.reload(
                    wait_until="domcontentloaded",
                    timeout=self.capture_timeout_ms,
                )
            deadline = monotonic() + self.capture_timeout_ms / 1000.0
            while "anti" not in captured:
                if page.is_closed():
                    raise MarketingAuthError("营销页已关闭，无法获取实时风控凭证")
                url = str(page.url or "")
                if _is_yingxiao_sso_bridge(url):
                    # 只有 mms 登录态时，营销域会经统一 SSO 自动补齐子域 Cookie。
                    # 此中间页不是登录失败，必须在同一个页面/上下文中等它跳回；
                    # 不能在这里提前抛错，也不能另开上下文丢掉刚写入的 Cookie。
                    if not sso_bridge_seen:
                        sso_bridge_seen = True
                        LOGGER.info("步骤:营销页自动SSO换票中")
                    if monotonic() >= deadline:
                        raise MarketingAuthError(
                            "等待营销页面完成登录态自动换取超时；请确认已登录拼多多商家后台"
                        )
                    page.wait_for_timeout(120)
                    continue
                if not _is_yingxiao_page(url):
                    raise MarketingAuthError(
                        "营销页面未登录或已跳转登录页，请先在统一自动化 Chrome 登录拼多多商家后台"
                    )
                if monotonic() >= deadline:
                    raise MarketingAuthError(
                        "等待营销页前端生成请求凭证超时；请确认页面能正常打开商品推广列表"
                    )
                page.wait_for_timeout(120)
        except MarketingAuthError:
            raise
        except Exception as exc:  # noqa: BLE001 - Playwright 错误可能含 URL/页面信息
            raise MarketingAuthError(
                f"营销页刷新或截获请求失败: {type(exc).__name__}"
            ) from exc
        finally:
            try:
                page.unroute(PROMOTION_LIST_PATTERN, handle_route)
            except Exception:  # noqa: BLE001
                pass

        anti = str(captured.get("anti") or "")
        if len(anti) < 20:
            raise MarketingAuthError("营销页没有生成有效的 anti-content")
        headers = self._sanitize_headers(captured.get("headers") or {})
        # XHR 的 Referer 应该就是当前页面；显式固定为列表页，后续报表请求也沿用
        # 同一来源（真实抓包显示营销域接口共用该 Referer）。
        headers["referer"] = PROMOTION_REFERER
        self._sync_cookies_to_client()
        auth = _BrowserAuth(value=anti, headers=headers, captured_at=monotonic())
        self._auth = auth
        self.capture_count += 1
        elapsed_ms = (monotonic() - started) * 1000.0
        LOGGER.info(
            "步骤:营销风控凭证就绪 来源=browser 序号=%d 长度=%d 耗时ms=%.0f",
            self.capture_count,
            len(anti),
            elapsed_ms,
        )
        return auth

    def _current_auth(self) -> _BrowserAuth:
        auth = self._auth
        if auth is None or (monotonic() - auth.captured_at) >= self.auth_ttl_seconds:
            return self._capture_fresh_auth()
        return auth

    def _invalidate_auth(self) -> None:
        self._auth = None
        try:
            self.client.clear_anti_content()
        except Exception:  # noqa: BLE001
            pass

    # -------------------------------------------------------------- 商品风控适配

    def _capture_product_auth(self) -> _ProductAuth:
        """刷新商品数据页，截获本次请求的 anti-content 与动态 TTF。

        两个观测缺一不可：请求头提供本次页面生成的 ``anti-content`` 与
        ``crawlerInfo``，TTF 决定该响应中私用区字符到 0-9 的映射。路由回调
        立刻 abort，凭证不会先在浏览器中消费；PddClient 随后在毫秒级发出。
        """

        self._connect()
        assert self._context is not None
        captured: Dict[str, Any] = {}
        font_responses: list[Any] = []
        page = self._product_page
        new_page = page is None or page.is_closed()
        if new_page:
            page = self._context.new_page()
            self._product_page = page

        def handle_route(route: Any) -> None:
            """只扣下商品明细 POST，其他静态资源和正常页面请求继续加载。"""

            request = route.request
            try:
                url = str(request.url or "")
                headers = {str(k).lower(): str(v) for k, v in request.headers.items()}
                anti = headers.get("anti-content") or ""
                post_data = str(request.post_data or "")
                is_target = (
                    request.method.upper() == "POST"
                    and PRODUCT_DETAIL_ROUTE in url
                    and "headers" not in captured
                )
                if is_target and anti and "crawlerInfo" in post_data:
                    captured["headers"] = headers
                    captured["anti"] = anti
                    # 首条请求只能使用此时页面已经拿到的字体。页面被中止后若
                    # 自动重试，还可能继续下载下一份 TTF；那些后来者不属于
                    # 本次凭证与响应，绝不能混入候选。保留响应对象快照，
                    # 等路由解除后在主线程安全读取正文。
                    captured["font_responses"] = tuple(font_responses)
                    route.abort()
                else:
                    route.continue_()
            except Exception:  # noqa: BLE001 - 页面加载异常由主循环超时统一报告
                try:
                    route.continue_()
                except Exception:
                    pass

        def handle_response(response: Any) -> None:
            """记录商品页动态字体响应对象，稍后在主流程读取二进制正文。"""

            try:
                url = str(response.url or "")
                req = response.request
                if (
                    req.method.upper() in ("GET", "POST")
                    and "pfile.pddpic.com/webspider-sdk-api/" in url
                    and ".ttf" in url
                ):
                    font_responses.append(response)
            except Exception:  # noqa: BLE001 - 单个响应对象异常不中断事件循环
                pass

        page.route(PRODUCT_DETAIL_PATTERN, handle_route)
        page.on("response", handle_response)
        started = monotonic()
        try:
            if new_page:
                page.goto(
                    PRODUCT_PAGE_URL,
                    wait_until="domcontentloaded",
                    timeout=self.capture_timeout_ms,
                )
            else:
                page.reload(
                    wait_until="domcontentloaded",
                    timeout=self.capture_timeout_ms,
                )
            deadline = monotonic() + self.capture_timeout_ms / 1000.0
            while "anti" not in captured or not font_responses:
                if page.is_closed():
                    raise MarketingAuthError("商品数据页已关闭，无法获取实时风控凭证")
                url = str(page.url or "")
                if "/login" in url.lower() or not url.startswith("https://mms.pinduoduo.com"):
                    raise MarketingAuthError(
                        "商品数据页未登录或已跳转登录页，请先在统一自动化 Chrome 登录拼多多商家后台"
                    )
                if monotonic() >= deadline:
                    raise MarketingAuthError(
                        "等待商品数据页前端生成请求凭证或动态字体超时；请确认商品数据页可正常打开"
                    )
                page.wait_for_timeout(100)
        except MarketingAuthError:
            raise
        except Exception as exc:  # noqa: BLE001 - 浏览器异常可能带页面 URL，不直接回传
            raise MarketingAuthError(
                f"商品数据页刷新或截获请求失败: {type(exc).__name__}"
            ) from exc
        finally:
            try:
                page.unroute(PRODUCT_DETAIL_PATTERN, handle_route)
            except Exception:  # noqa: BLE001
                pass
            try:
                page.remove_listener("response", handle_response)
            except Exception:  # noqa: BLE001
                pass

        anti = str(captured.get("anti") or "")
        if len(anti) < 20:
            raise MarketingAuthError("商品数据页没有生成有效的 anti-content")
        # 正常情况下首条请求发出前字体已加载；若事件时间略晚，则以首条请求
        # 之后第一条字体响应兜底。请求被中止后的重试资源已由上面的快照排除。
        captured_responses = captured.get("font_responses") or ()
        candidate_responses = tuple(captured_responses) or tuple(font_responses)
        decoders: list[SpiderFontDecoder] = []
        seen_mappings: set[tuple[tuple[str, str], ...]] = set()
        # 首条请求通常使用最近加载的字体；按逆序优先验证，再保留其余候选。
        for response in reversed(candidate_responses):
            try:
                font_bytes = response.body()
                if not font_bytes:
                    continue
                decoder = SpiderFontDecoder(bytes(font_bytes))
            except Exception:  # noqa: BLE001 - 尝试前一份响应，全部失败再报告
                continue
            signature = decoder.mapping_signature
            if signature not in seen_mappings:
                seen_mappings.add(signature)
                decoders.append(decoder)
        if not decoders:
            raise MarketingAuthError("商品数据页未返回可识别且可读取的动态字体")
        headers = self._sanitize_product_headers(captured.get("headers") or {})
        if not headers.get("origin"):
            headers["origin"] = PRODUCT_ORIGIN
        self._sync_cookies_to_client()
        auth = _ProductAuth(
            value=anti,
            headers=headers,
            font=decoders[0],
            fonts=tuple(decoders),
            captured_at=monotonic(),
        )
        # 这里先保留首候选；真正返回数据后由 _select_product_decoder 按本次
        # 响应里的私用区码点择优覆盖。若响应没有混淆字符，首候选可直接使用。
        self._product_decoder = decoders[0]
        self.capture_count += 1
        elapsed_ms = (monotonic() - started) * 1000.0
        LOGGER.info(
            "步骤:商品风控凭证与动态字体就绪 来源=browser 序号=%d 凭证长度=%d 候选字体=%d 字形数=%d 耗时ms=%.0f",
            self.capture_count,
            len(anti),
            len(decoders),
            decoders[0].mapping_size,
            elapsed_ms,
        )
        return auth

    @staticmethod
    def _select_product_decoder(
        parsed: Any, candidates: tuple[SpiderFontDecoder, ...]
    ) -> Optional[SpiderFontDecoder]:
        """按响应实际出现的全部私用区字符选择字体；不配套时显式拒绝。

        商品接口不同字段共用同一份动态字体，所以正确候选必须能严格解码
        响应中每一段含私用区字符的文本。若两个候选都完整覆盖但解出的结果
        不同，说明存在歧义，宁可拒绝也不猜测财务数字；若响应没有私用区
        字符，则任取首候选（纯明文不需要映射）。
        """

        if not candidates:
            return None
        obfuscated: list[str] = []

        def collect(value: Any) -> None:
            """递归收集响应中真正含私用区字符的字符串，忽略普通业务文本。"""

            if isinstance(value, str):
                if any(0xE000 <= ord(ch) <= 0xF8FF for ch in value):
                    obfuscated.append(value)
            elif isinstance(value, Mapping):
                for item in value.values():
                    collect(item)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    collect(item)

        collect(parsed)
        if not obfuscated:
            return candidates[0]
        matches: list[tuple[SpiderFontDecoder, tuple[str, ...]]] = []
        for candidate in candidates:
            try:
                decoded = tuple(candidate.decode_text(text, strict=True) for text in obfuscated)
            except SpiderFontError:
                continue
            matches.append((candidate, decoded))
        if not matches:
            raise MarketingAuthError("商品响应与页面捕获的动态字体均不配套，拒绝写入未解码字符")
        outputs = {decoded for _candidate, decoded in matches}
        if len(outputs) != 1:
            raise MarketingAuthError("多个动态字体候选均可解码该响应但结果不一致，拒绝猜测")
        return matches[0][0]

    def decode_product_text(self, value: str, *, strict: bool = False) -> str:
        """用最近一次成功请求配套的字体解码字段文本，不记录原值。"""

        if not isinstance(value, str):
            return value
        decoder = self._product_decoder
        if decoder is None:
            if strict and any(0xE000 <= ord(ch) <= 0xF8FF for ch in value):
                raise MarketingAuthError("商品响应含动态字体字符但当前没有可用解码器")
            return value
        try:
            return decoder.decode_text(value, strict=strict)
        except SpiderFontError as exc:
            raise MarketingAuthError(f"商品动态字体字段解码失败: {exc}") from exc

    def product_post(
        self,
        path: str,
        *,
        json_body: Mapping[str, Any],
        headers: Optional[Mapping[str, str]] = None,
        **kwargs: Any,
    ) -> Any:
        """用商品页实时凭证发送 POST，每次都换取同页面配套的新字体。"""

        waits = (0,) + tuple(getattr(self.client, "retry_backoff_ms", ()) or ())
        last_error: Optional[Exception] = None
        for index, wait_ms in enumerate(waits):
            if wait_ms:
                sleep(wait_ms / 1000.0)
            try:
                # 进程内首次立即执行；后续翻页、重试及新任务都在闸门前随机等待，
                # 锁一直持有到本次请求的响应解析/字体选择结束，避免并行越过节流。
                with self._request_slot():
                    # 每次尝试都重新截获，旧字体映射不跨响应复用。
                    self._product_decoder = None
                    auth = self._capture_product_auth()
                    self.client.apply_anti_content(
                        AntiContent(
                            value=auth.value,
                            visit_time="",
                            referer=str(auth.headers.get("referer") or PRODUCT_ORIGIN),
                            source="browser-product-report",
                            extra_headers=dict(auth.headers),
                        )
                    )
                    payload = dict(json_body)
                    payload["crawlerInfo"] = auth.value
                    request_headers: Dict[str, Any] = dict(headers or {})
                    request_headers.setdefault("origin", PRODUCT_ORIGIN)
                    request_headers.setdefault(
                        "referer", str(auth.headers.get("referer") or PRODUCT_ORIGIN)
                    )
                    # 页面请求没有这两项时清掉 PddClient 的默认值；若捕获到了则保留。
                    request_headers.setdefault("x-requested-with", None)
                    request_headers.setdefault("accept-language", None)
                    response = self.client.request(
                        "POST",
                        path,
                        json=payload,
                        headers=request_headers,
                        **kwargs,
                    )
                    parsed = self.client.parse_response(response)
                    # 首条请求后页面可能已重试并加载下一份字体，候选在捕获时即已
                    # 冻结；现在按响应实际私用区码点选择唯一严格可解的字体并在
                    # 返回前写入，collector 随后的 decode_product_text 才使用它。
                    candidates = tuple(getattr(auth, "fonts", ()) or ())
                    if isinstance(auth.font, SpiderFontDecoder):
                        candidates = (auth.font,) + tuple(
                            item for item in candidates if item is not auth.font
                        )
                    # 同一映射可能由首候选和 fonts 重复携带，私有方法不依赖去重。
                    unique_candidates: list[SpiderFontDecoder] = []
                    seen: set[tuple[tuple[str, str], ...]] = set()
                    for item in candidates:
                        if item.mapping_signature not in seen:
                            seen.add(item.mapping_signature)
                            unique_candidates.append(item)
                    self._product_decoder = self._select_product_decoder(
                        parsed, tuple(unique_candidates)
                    )
                    return parsed
            except PddRateLimited as exc:
                last_error = exc
                self._product_decoder = None
                self._invalidate_auth()
                LOGGER.warning(
                    "步骤:商品接口限流 attempt=%d/%d code=%s，刷新凭证与字体后重试",
                    index + 1,
                    len(waits),
                    getattr(exc, "code", None),
                )
                if index == len(waits) - 1:
                    raise
            except PddApiError as exc:
                # 商品接口实测过 anti-content 失效/过期时返回业务失败；请求体由
                # 同一采集器生成且参数固定，所以这里换新鲜凭证整体重试。权限等
                # 持续业务错误在重试耗尽后原样抛出，仍能从错误码定位原因。
                last_error = exc
                self._product_decoder = None
                self._invalidate_auth()
                LOGGER.warning(
                    "步骤:商品接口业务异常 attempt=%d/%d code=%s，刷新凭证与字体后重试",
                    index + 1,
                    len(waits),
                    getattr(exc, "code", None),
                )
                if index == len(waits) - 1:
                    raise
            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
                requests.exceptions.ChunkedEncodingError,
            ) as exc:
                last_error = exc
                self._product_decoder = None
                self._invalidate_auth()
                LOGGER.warning(
                    "步骤:商品接口网络异常 attempt=%d/%d error=%s",
                    index + 1,
                    len(waits),
                    type(exc).__name__,
                )
                if index == len(waits) - 1:
                    raise PddApiError(
                        f"商品接口网络失败（已重试 {len(waits) - 1} 次）：{type(exc).__name__}",
                        body={},
                    ) from exc
        if last_error is not None:  # pragma: no cover - 理论上不会到
            raise last_error
        raise PddApiError("商品请求重试逻辑异常：未执行任何请求")

    # ---------------------------------------------------------------- 业务请求

    def marketing_post(
        self,
        path: str,
        *,
        json_body: Mapping[str, Any],
        headers: Optional[Mapping[str, str]] = None,
        **kwargs: Any,
    ) -> Any:
        """用实时凭证发送一个营销 POST，失败时刷新凭证并退避重试。

        ``PddClient.api_post`` 的自动重试会调用本地 ``ensure_anti`` 生成 mms 凭证，
        无法同步更新已经序列化的 body.crawlerInfo，所以这里直接调用
        ``client.request`` + ``client.parse_response``，由本适配器保持头与请求体
        完全一致。只对限流/传输异常重试；参数错误会立即抛出。
        """

        waits = (0,) + tuple(getattr(self.client, "retry_backoff_ms", ()) or ())
        last_error: Optional[Exception] = None
        for index, wait_ms in enumerate(waits):
            if wait_ms:
                sleep(wait_ms / 1000.0)
            try:
                # 与商品入口共用同一进程级闸门，重试与重新取凭证都不能绕过等待。
                with self._request_slot():
                    auth = self._current_auth()
                    # 每次尝试都把当前凭证写入客户端，清掉上一轮可能残留的头。
                    self.client.apply_anti_content(
                        AntiContent(
                            value=auth.value,
                            visit_time="",
                            referer=PROMOTION_REFERER,
                            source="browser-yingxiao",
                            extra_headers=dict(auth.headers),
                        )
                    )
                    # crawlerInfo 必须与请求头 anti-content 完全一致；复制原字典，
                    # 避免重试时污染采集器或测试替身持有的请求体。
                    payload = dict(json_body)
                    payload["crawlerInfo"] = auth.value
                    request_headers: Dict[str, Any] = dict(headers or {})
                    request_headers.setdefault("referer", PROMOTION_REFERER)
                    request_headers.setdefault("origin", None)
                    request_headers.setdefault("x-requested-with", None)
                    request_headers.setdefault("accept-language", None)
                    response = self.client.request(
                        "POST",
                        path,
                        json=payload,
                        headers=request_headers,
                        **kwargs,
                    )
                    return self.client.parse_response(response)
            except PddRateLimited as exc:
                last_error = exc
                self._invalidate_auth()
                LOGGER.warning(
                    "步骤:营销接口风控拦截 attempt=%d/%d code=%s，刷新凭证后重试",
                    index + 1,
                    len(waits),
                    getattr(exc, "code", None),
                )
                if index == len(waits) - 1:
                    raise
            except PddApiError as exc:
                # 实测同一列表凭证被连续拿去查报表时，可能返回
                # ``mikasaErrorCode=12 / 系统校验参数异常``；它与请求参数无关，
                # 换成每请求新截获的凭证后稳定成功。只对这一可复现的风控业务码
                # 重试，真正的参数/权限错误仍立即抛出，避免掩盖采集问题。
                body = getattr(exc, "body", None)
                body = body if isinstance(body, Mapping) else {}
                mikasa_code = body.get("mikasaErrorCode")
                error_msg = str(body.get("errorMsg") or body.get("error_msg") or "")
                auth_like_error = mikasa_code == 12 or "系统校验参数异常" in error_msg
                if not auth_like_error:
                    raise
                last_error = exc
                self._invalidate_auth()
                LOGGER.warning(
                    "步骤:营销接口校验码12 attempt=%d/%d，刷新凭证后重试",
                    index + 1,
                    len(waits),
                )
                if index == len(waits) - 1:
                    raise
            except (
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
                requests.exceptions.ChunkedEncodingError,
            ) as exc:
                last_error = exc
                self._invalidate_auth()
                LOGGER.warning(
                    "步骤:营销接口网络异常 attempt=%d/%d error=%s",
                    index + 1,
                    len(waits),
                    type(exc).__name__,
                )
                if index == len(waits) - 1:
                    raise PddApiError(
                        f"营销接口网络失败（已重试 {len(waits) - 1} 次）：{type(exc).__name__}",
                        body={},
                    ) from exc
        if last_error is not None:  # pragma: no cover - 理论上不会到
            raise last_error
        raise PddApiError("营销请求重试逻辑异常：未执行任何请求")
