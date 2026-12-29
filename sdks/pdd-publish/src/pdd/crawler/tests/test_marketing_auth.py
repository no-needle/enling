"""营销域自动 SSO 识别与凭证截获流程的离线回归测试。

生产 恩零 账号只有 mms 登录态时，首次打开 `yingxiao.pinduoduo.com`
会短暂经过 `mms.pinduoduo.com/login/sso?...platform=yingxiao&redirectUrl=...`，
再自动回到营销域写入 `SUB_PASS_ID`。这里用假页面按顺序模拟该跳转，
验证适配器不会把临时 SSO 桥接页误判成“未登录”，且仍能截获首条请求。
"""

# pytest：参数化 URL 安全用例、异常断言与 monkeypatch。
import pytest
# requests：仅构造真实的 CookieJar，验证 Cookie 回写到客户端的形状。
import requests

# 被测营业层适配器和私有的 URL 判定函数。
from pdd.crawler.profit_crawler.marketing import (
    BrowserMarketingClient,
    MarketingAuthError,
    PROMOTION_REFERER,
    _is_yingxiao_page,
    _is_yingxiao_sso_bridge,
)


SSO_URL = (
    "https://mms.pinduoduo.com/login/sso"
    "?redirectUrl=https%3A%2F%2Fyingxiao.pinduoduo.com%2Fgoods%2Fpromotion%2Flist"
    "&platform=yingxiao&accessType=auto"
)
YINGXIAO_URL = "https://yingxiao.pinduoduo.com/goods/promotion/list?msfrom=mms_sidenav"


class _FakeClient:
    """只提供适配器会触碰的 Session CookieJar 与持久化开关。"""

    def __init__(self) -> None:
        self.session = requests.Session()
        self.auto_persist = False
        self.saved = 0

    def save_session(self) -> None:
        self.saved += 1


class _FakeRequest:
    """模拟营销列表 XHR 的请求行和请求头。"""

    method = "POST"
    url = (
        "https://yingxiao.pinduoduo.com/mms-gateway/venus/api/"
        "goods/promotion/v3/list"
    )
    headers = {
        "anti-content": "fresh-anti-content-from-spider-sdk",
        "referer": PROMOTION_REFERER,
        "crawler-info": "fixture",
    }


class _FakeRoute:
    """模拟 Playwright 路由：记录是否在离开发送前被 abort。"""

    request = _FakeRequest()

    def __init__(self) -> None:
        self.aborted = False
        self.continued = False

    def abort(self) -> None:
        self.aborted = True

    def continue_(self) -> None:
        self.continued = True


class _FakeContext:
    """返回带营销域补齐 Cookie 的假上下文，供同步与持久化断言使用。"""

    def __init__(self, page: "_FakePage") -> None:
        self.page = page

    def new_page(self) -> "_FakePage":
        return self.page

    def cookies(self) -> list[dict[str, object]]:
        return [
            {
                "name": "PASS_ID",
                "value": "fixture-mms",
                "domain": "mms.pinduoduo.com",
                "path": "/",
                "secure": True,
            },
            {
                "name": "SUB_PASS_ID",
                "value": "fixture-yx",
                "domain": "yingxiao.pinduoduo.com",
                "path": "/",
                "secure": True,
            },
            {
                "name": "_nano_fp",
                "value": "fixture-fp",
                "domain": ".pinduoduo.com",
                "path": "/",
                "secure": True,
            },
        ]


class _FakePage:
    """按“SSO 桥接页→营销页→生成本次请求”的顺序驱动适配器循环。"""

    def __init__(self, initial_url: str, *, capture: bool) -> None:
        self.url = initial_url
        self.capture = capture
        self.route_handler = None
        self.route_aborted = False
        self.waits = 0
        self.closed = False

    def route(self, pattern: str, handler) -> None:
        self.route_handler = handler

    def unroute(self, pattern: str, handler) -> None:
        if self.route_handler is handler:
            self.route_handler = None

    def goto(self, url: str, wait_until: str, timeout: int) -> None:
        assert url == PROMOTION_REFERER

    def is_closed(self) -> bool:
        return self.closed

    def wait_for_timeout(self, milliseconds: int) -> None:
        self.waits += 1
        if not self.capture:
            return
        if self.waits == 1:
            # 离开 mms SSO 桥接页，浏览器已经落在营销域。
            self.url = YINGXIAO_URL
            return
        if self.waits == 2 and self.route_handler is not None:
            # 营销页脚本生成 anti-content 后会发首条列表 XHR，交给适配器截获。
            route = _FakeRoute()
            self.route_handler(route)
            assert route.aborted and not route.continued


def _adapter_with_page(monkeypatch, page: _FakePage) -> BrowserMarketingClient:
    client = _FakeClient()
    adapter = BrowserMarketingClient(
        client, cdp_url="http://127.0.0.1:9222", capture_timeout_ms=2000
    )
    context = _FakeContext(page)

    def fake_connect() -> None:
        adapter._context = context

    monkeypatch.setattr(adapter, "_connect", fake_connect)
    return adapter


@pytest.mark.parametrize(
    "url",
    [
        SSO_URL,
        (
            "https://mms.pinduoduo.com/login/sso"
            "?redirectUrl=https%3A%2F%2Fyingxiao.pinduoduo.com%2Fgoods%2Fgoods_effect"
            "&platform=yingxiao&accessType=auto"
        ),
    ],
)
def test_marketing_sso_bridge_is_the_only_allowed_intermediate(url: str) -> None:
    """带营销域 HTTPS redirectUrl 的 mms SSO 地址可等待，不当作未登录。"""

    assert _is_yingxiao_sso_bridge(url) is True
    assert _is_yingxiao_page(url) is False


@pytest.mark.parametrize(
    "url",
    [
        YINGXIAO_URL,
        "",
        "about:blank",
        "https://mms.pinduoduo.com/login?platform=yingxiao",
        "https://mms.pinduoduo.com/login/sso?platform=yingxiao&redirectUrl=https%3A%2F%2Fexample.com",
        "https://mms.pinduoduo.com/login/sso?platform=other&redirectUrl=https%3A%2F%2Fyingxiao.pinduoduo.com%2F",
        "https://mms.pinduoduo.com/login/sso?platform=yingxiao&redirectUrl=http%3A%2F%2Fyingxiao.pinduoduo.com%2F",
        "https://mms.pinduoduo.com/login/sso?platform=yingxiao&redirectUrl=https%3A%2F%2Fyingxiao.pinduoduo.com.evil.example%2F",
        "https://evil.example/login/sso?platform=yingxiao&redirectUrl=https%3A%2F%2Fyingxiao.pinduoduo.com%2F",
    ],
)
def test_marketing_sso_bridge_rejects_unrelated_or_unsafe_urls(url: str) -> None:
    """实际登录页、非 HTTPS 或伪造目标域名的地址不得被放行等待。"""

    assert _is_yingxiao_sso_bridge(url) is False


def test_capture_fresh_auth_waits_through_sso_and_syncs_marketing_cookies(
    monkeypatch,
) -> None:
    """从 mms SSO 中间页返回营销页后，截获凭证并回写子域 Cookie。"""

    page = _FakePage(SSO_URL, capture=True)
    adapter = _adapter_with_page(monkeypatch, page)

    auth = adapter._capture_fresh_auth()

    assert auth.value == "fresh-anti-content-from-spider-sdk"
    assert auth.headers["referer"] == PROMOTION_REFERER
    assert adapter.capture_count == 1
    assert page.waits == 2
    assert page.route_handler is None
    cookie_names = {cookie.name for cookie in adapter.client.session.cookies}
    assert {"PASS_ID", "SUB_PASS_ID", "_nano_fp"} <= cookie_names
    assert adapter.client.auto_persist is False
    assert adapter.client.saved == 0


def test_capture_fresh_auth_still_rejects_real_login_page(monkeypatch) -> None:
    """若没有自动 SSO 可走、页面停在真实登录页，应保持立即失败的语义。"""

    login_url = (
        "https://mms.pinduoduo.com/login"
        "?redirectUrl=https%3A%2F%2Fyingxiao.pinduoduo.com%2Fgoods%2Fpromotion%2Flist"
    )
    page = _FakePage(login_url, capture=False)
    adapter = _adapter_with_page(monkeypatch, page)

    with pytest.raises(MarketingAuthError, match="未登录或已跳转登录页"):
        adapter._capture_fresh_auth()

    assert page.waits == 0
    assert page.route_handler is None
    assert adapter.capture_count == 0
