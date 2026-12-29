"""真实请求适配器的节流离线测试：不访问网络，不实际等待。

通过假的 HTTP 客户端、时钟等待函数和随机函数验证：默认相邻真实尝试在
10–20 秒之间随机等待；正常翻页、失败重试、重新取凭证，以及新建适配器后的
相邻平台请求都不能绕过同一个进程级节流闸门。
"""

# types：标准库的类型标注。
from typing import Any

# pytest：测试框架，提供 monkeypatch 与异常断言。
import pytest

# pdd.client.PddApiError：模拟营销接口业务失败，触发同一请求的凭证刷新重试。
from pdd.client import PddApiError

# marketing：导入模块对象以便替换其随机数和 sleep；生产代码不因测试改动。
import pdd.crawler.profit_crawler.marketing as marketing
from pdd.crawler.profit_crawler.marketing import (
    BrowserMarketingClient,
    PROMOTION_REFERER,
    _BrowserAuth,
    _ProductAuth,
)
from pdd.crawler.profit_crawler.collectors import MARKETING_BASE, PRODUCT_DETAIL_URL, PRODUCT_ORIGIN


class _FakeHttpClient:
    """最小 HTTP 替身：按序返回成功或抛出预设业务异常，并统计真实请求次数。"""

    auto_persist = False
    # product_post 会在首元素外加一次立即尝试；营销测试也固定为两轮尝试机会。
    retry_backoff_ms = (0,)

    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.anti: Any = None

    def apply_anti_content(self, anti: Any) -> None:
        self.anti = anti

    def clear_anti_content(self) -> None:
        self.anti = None

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self.calls.append({"method": method, "path": path, **kwargs})
        return self.responses.pop(0)

    def parse_response(self, response: Any) -> Any:
        if isinstance(response, Exception):
            raise response
        return response


def _record_waits(monkeypatch: pytest.MonkeyPatch, wait_ms: int) -> tuple[list[tuple[int, int]], list[float]]:
    """替换随机数和 sleep：记录抽样上下界与最终等待秒数，不消耗真实时间。"""

    picks: list[tuple[int, int]] = []
    sleeps: list[float] = []

    def fake_uniform(low: float, high: float) -> float:
        picks.append((int(low), int(high)))
        return float(wait_ms)

    monkeypatch.setattr(marketing, "uniform", fake_uniform)
    monkeypatch.setattr(marketing, "sleep", lambda seconds: sleeps.append(seconds))
    return picks, sleeps


@pytest.fixture(autouse=True)
def _fresh_request_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个测试从全新进程闸门开始，避免模块级节流状态让测试互相影响。"""

    monkeypatch.setattr(marketing, "_REQUEST_GATE", marketing._PlatformRequestGate())


def _browser_auth() -> _BrowserAuth:
    return _BrowserAuth(
        value="synthetic-marketing-anti",
        headers={
            "origin": MARKETING_BASE,
            "referer": PROMOTION_REFERER,
            "anti-content": "synthetic-marketing-anti",
        },
        captured_at=1.0,
    )


def test_marketing_requests_wait_random_ten_to_twenty_seconds_between_attempts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """连续两页营销请求：第 1 页立即发，第 2 页前抽取默认 [10s, 20s] 窗口并等待。"""

    picks, sleeps = _record_waits(monkeypatch, wait_ms=15000)
    http = _FakeHttpClient([{"success": True, "page": 1}, {"success": True, "page": 2}])
    adapter = BrowserMarketingClient(http, cdp_url="http://127.0.0.1:9222")
    monkeypatch.setattr(adapter, "_current_auth", lambda: _browser_auth())

    adapter.marketing_post("/synthetic/list", json_body={"pageNumber": 1})
    adapter.marketing_post("/synthetic/list", json_body={"pageNumber": 2})

    assert len(http.calls) == 2
    assert picks == [(10000, 20000)]
    assert sleeps == [15.0]


def test_marketing_retry_refreshes_credentials_only_after_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同页首次返回业务校验错误后，第二次尝试同样要等满抽中的随机间隔。"""

    picks, sleeps = _record_waits(monkeypatch, wait_ms=12345)
    error = PddApiError("模拟校验参数异常", code=12, body={"mikasaErrorCode": 12})
    http = _FakeHttpClient([error, {"success": True}])
    adapter = BrowserMarketingClient(http, cdp_url="http://127.0.0.1:9222")
    monkeypatch.setattr(adapter, "_current_auth", lambda: _browser_auth())

    parsed = adapter.marketing_post("/synthetic/list", json_body={"pageNumber": 1})

    assert parsed == {"success": True}
    assert len(http.calls) == 2
    assert [call["json"]["crawlerInfo"] for call in http.calls] == [
        "synthetic-marketing-anti",
        "synthetic-marketing-anti",
    ]
    assert picks == [(10000, 20000)]
    assert sleeps == [12.345]


def test_product_requests_wait_between_pages_before_loading_new_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """商品总成交翻页走统一节流：第 2 页截获新凭证前等待默认 10–20 秒。"""

    picks, sleeps = _record_waits(monkeypatch, wait_ms=15321)
    http = _FakeHttpClient([{"success": True, "page": 1}, {"success": True, "page": 2}])
    adapter = BrowserMarketingClient(http, cdp_url="http://127.0.0.1:9222")
    auth = _ProductAuth(
        value="synthetic-product-anti",
        headers={"origin": PRODUCT_ORIGIN, "referer": PRODUCT_ORIGIN + "/sycm/goods_effect"},
        font=object(),
        captured_at=1.0,
    )
    captures: list[float] = []

    def fake_capture() -> _ProductAuth:
        captures.append(1.0)
        return auth

    monkeypatch.setattr(adapter, "_capture_product_auth", fake_capture)
    adapter.product_post(PRODUCT_DETAIL_URL, json_body={"pageNum": 1, "pageSize": 10})
    adapter.product_post(PRODUCT_DETAIL_URL, json_body={"pageNum": 2, "pageSize": 10})

    assert len(http.calls) == 2
    assert len(captures) == 2
    assert picks == [(10000, 20000)]
    assert sleeps == [15.321]


def test_independent_adapters_and_both_request_entries_share_one_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """前一个任务适配器发营销请求，后一个任务的新适配器取商品凭证也必须等待。"""

    picks, sleeps = _record_waits(monkeypatch, wait_ms=17432)
    marketing_http = _FakeHttpClient([{"success": True, "page": 1}])
    product_http = _FakeHttpClient([{"success": True, "page": 1}])
    first_adapter = BrowserMarketingClient(marketing_http, cdp_url="http://127.0.0.1:9222")
    next_adapter = BrowserMarketingClient(product_http, cdp_url="http://127.0.0.1:9222")
    monkeypatch.setattr(first_adapter, "_current_auth", lambda: _browser_auth())
    auth = _ProductAuth(
        value="synthetic-product-anti",
        headers={"origin": PRODUCT_ORIGIN, "referer": PRODUCT_ORIGIN + "/sycm/goods_effect"},
        font=object(),
        captured_at=1.0,
    )
    captures: list[str] = []

    def fake_capture() -> _ProductAuth:
        captures.append("captured")
        return auth

    monkeypatch.setattr(next_adapter, "_capture_product_auth", fake_capture)

    first_adapter.marketing_post("/synthetic/list", json_body={"pageNumber": 1})
    next_adapter.product_post(PRODUCT_DETAIL_URL, json_body={"pageNum": 1, "pageSize": 10})

    assert len(marketing_http.calls) == 1
    assert len(product_http.calls) == 1
    assert captures == ["captured"]
    assert picks == [(10000, 20000)]
    assert sleeps == [17.432]


def test_product_retry_waits_and_reacquires_credentials_under_shared_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """商品接口重试：失败尝试释放闸门后，下一次尝试须先等待再重新截获凭证。"""

    picks, sleeps = _record_waits(monkeypatch, wait_ms=11111)
    error = PddApiError("模拟商品接口业务异常", code=54001, body={})
    http = _FakeHttpClient([error, {"success": True}])
    adapter = BrowserMarketingClient(http, cdp_url="http://127.0.0.1:9222")
    auth = _ProductAuth(
        value="synthetic-product-anti",
        headers={"origin": PRODUCT_ORIGIN, "referer": PRODUCT_ORIGIN + "/sycm/goods_effect"},
        font=object(),
        captured_at=1.0,
    )
    events: list[str] = []

    def fake_capture() -> _ProductAuth:
        events.append("capture")
        return auth

    def fake_request(method: str, path: str, **kwargs: Any) -> Any:
        events.append("request")
        return _FakeHttpClient.request(http, method, path, **kwargs)

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        events.append("sleep")

    monkeypatch.setattr(adapter, "_capture_product_auth", fake_capture)
    monkeypatch.setattr(http, "request", fake_request)
    monkeypatch.setattr(marketing, "sleep", fake_sleep)

    assert adapter.product_post(
        PRODUCT_DETAIL_URL, json_body={"pageNum": 1, "pageSize": 10}
    ) == {"success": True}
    assert events == [
        "capture",
        "request",
        "sleep",
        "capture",
        "request",
    ]
    assert picks == [(10000, 20000)]
    assert sleeps == [11.111]


@pytest.mark.parametrize("interval", [(20000, 10000), (-1, 0), (10000,), (object(),)])
def test_request_interval_configuration_rejects_invalid_bounds(interval: Any) -> None:
    """反向或不足两项的间隔配置在构造时失败，避免上线后无声跳过等待。"""

    with pytest.raises(ValueError, match="request_interval_ms"):
        BrowserMarketingClient(object(), cdp_url="http://127.0.0.1:9222", request_interval_ms=interval)
