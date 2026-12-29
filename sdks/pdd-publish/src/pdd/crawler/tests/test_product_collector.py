"""商品总成交采集测试：动态字体、字段映射、分页完整性、版本与风控适配。

所有测试都使用本地字体样例或内存响应，不访问拼多多、浏览器或 MySQL。
"""

# copy：标准库，深拷贝输入响应，确认适配器不会改坏采集器持有的对象。
from copy import deepcopy
# datetime：标准库，构造固定业务日期。
from datetime import date
# pathlib：标准库，定位随测试提交的真实动态字体样例。
from pathlib import Path
# typing：标准库类型标注。
from typing import Any

# pytest：测试框架，负责参数化、异常断言和临时 monkeypatch。
import pytest

from pdd.client import PddApiError
from pdd.crawler.profit_crawler.collectors import (
    PRODUCT_DETAIL_URL,
    PRODUCT_ORIGIN,
    ProductCollector,
)
from pdd.crawler.profit_crawler.marketing import (
    BrowserMarketingClient,
    MarketingAuthError,
    _ProductAuth,
)
from pdd.crawler.profit_crawler.models import CollectionTask, validate_record
from pdd.crawler.profit_crawler.spider_font import SpiderFontDecoder, SpiderFontError

FIXTURE_FONT = Path(__file__).resolve().parent / "fixtures" / "pdd_spider_font_sample.ttf"
ALT_FIXTURE_FONT = (
    Path(__file__).resolve().parent / "fixtures" / "pdd_spider_font_sample_alt.ttf"
)


def _task() -> CollectionTask:
    return CollectionTask(
        shop_id="SHOP_001",
        business_date=date(2026, 12, 27),
        scopes=["product"],
    )


def _body(total: int, rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"success": True, "result": {"totalNum": total, "goodsDetailList": rows}}


def _row(goods_id: str, *, uv: str = "\ue101,\ue102\ue103\ue104") -> dict[str, Any]:
    """构造一条与真实接口同形的混淆行；简单假字体把 E100..E109 映射为 0..9。"""

    return {
        "goodsId": goods_id,
        "goodsName": "商品\ue101\ue102",
        "statDate": "2026-12-27",
        "goodsUv": uv,
        "goodsVcr": "\ue101\ue102.\ue103\ue105%",
        "goodsPv": "\ue101\ue102,\ue103\ue104\ue105",
        "extraMetrics": {
            "gmv": "\ue101,\ue102\ue103\ue104.\ue105\ue106",
            "plain": "ok",
        },
    }


def _fake_decode(value: Any, *, strict: bool = False) -> Any:
    """模拟 BrowserMarketingClient.decode_product_text 的字符替换与严格校验。"""

    if not isinstance(value, str):
        return value
    mapped = "".join(
        str(ord(char) - 0xE100) if 0xE100 <= ord(char) <= 0xE109 else char
        for char in value
    )
    if strict and any(0xE000 <= ord(char) <= 0xF8FF for char in mapped):
        raise ValueError("测试响应含未映射私用区字符")
    return mapped


class FakeProductClient:
    """按页码返回内存响应，并记录商品请求路径；marketing_post 被误调用会立刻失败。"""

    def __init__(self, pages: dict[int, dict[str, Any]]) -> None:
        self.pages = pages
        self.calls: list[dict[str, Any]] = []

    def product_post(self, endpoint: str, *, json_body: dict[str, Any], headers: Any = None) -> Any:
        self.calls.append(
            {"endpoint": endpoint, "body": deepcopy(json_body), "headers": dict(headers or {})}
        )
        return self.pages[json_body["pageNum"]]

    def marketing_post(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("商品接口不应走营销请求")

    def api_post(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("有 product_post 时不应回退 api_post")

    def decode_product_text(self, value: Any, *, strict: bool = False) -> Any:
        return _fake_decode(value, strict=strict)


def test_product_collector_real_font_decodes_all_metrics_and_paginates() -> None:
    """真实 TTF 决定动态映射，商品行两页 3 条全量取回并解码核心/附加指标。"""

    decoder = SpiderFontDecoder(FIXTURE_FONT.read_bytes())

    class RealFontClient:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def product_post(self, endpoint: str, *, json_body: dict[str, Any], headers: Any = None) -> Any:
            self.calls.append({"endpoint": endpoint, "body": deepcopy(json_body), "headers": headers})
            # 样例字体映射（按码点升序）：E4D8=7 E547=8 E55B=1 E6A8=3 E762=0
            # E82B=6 E87D=9 E8C7=5 EC62=2 EDF0=4。用这份映射构造本次页面响应。
            def pua(text: str) -> str:
                digit_to_char = {digit: char for char, digit in decoder._mapping.items()}
                return "".join(digit_to_char.get(char, char) for char in text)

            if json_body["pageNum"] == 1:
                return _body(
                    3,
                    [
                        {
                            "goodsId": "1046132329112",
                            "goodsName": pua("测试商品12"),
                            "statDate": "2026-12-27",
                            "goodsUv": pua("1,234"),
                            "goodsVcr": pua("12.35%"),
                            "goodsPv": pua("45,678"),
                            "promoUv": pua("987"),
                        },
                        {
                            "goodsId": "1046132329113",
                            "goodsName": "普通商品",
                            "statDate": "2026-12-27",
                            "goodsUv": pua("0"),
                            "goodsVcr": pua("0.00%"),
                        },
                    ],
                )
            return _body(
                3,
                [
                    {
                        "goodsId": "1046132329114",
                        "goodsName": pua("商品3"),
                        "statDate": "2026-12-27",
                        "goodsUv": pua("56"),
                        "goodsVcr": pua("98.07%"),
                    }
                ],
            )

        def decode_product_text(self, value: Any, *, strict: bool = False) -> Any:
            return decoder.decode_text(value, strict=strict)

    client = RealFontClient()
    records = ProductCollector(client=client, page_size=2).collect(_task())

    assert [call["body"]["pageNum"] for call in client.calls] == [1, 2]
    for call in client.calls:
        assert call["endpoint"] == PRODUCT_DETAIL_URL
        assert call["headers"] == {"origin": PRODUCT_ORIGIN}
        assert call["body"]["startDate"] == call["body"]["endDate"] == "2026-12-27"
        assert call["body"]["queryType"] == 6
        assert call["body"]["pageSize"] == 2
        assert call["body"]["actVs"] == 1
    assert len(records) == 3
    assert all(record.schema_version == 2 for record in records)
    for record in records:
        validate_record(record)

    first = records[0].data
    assert records[0].business_key == {"shop_id": "SHOP_001", "goods_id": "1046132329112"}
    assert first["goods_id"] == "1046132329112"
    assert first["goods_name"] == "测试商品12"
    assert first["stat_date"] == "2026-12-27"
    assert first["new_goods_visitors"] == "1,234"
    assert first["conversion_rate"] == "12.35%"
    assert first["goods_pv"] == "45,678"
    assert first["decoded_fields"]["goodsUv"] == "1,234"
    assert first["decoded_fields"]["goodsVcr"] == "12.35%"
    assert first["decoded_fields"]["goodsName"] == "测试商品12"
    assert first["decoded_fields"]["promoUv"] == "987"
    assert first["raw"]["goodsUv"] != "1,234"
    assert first["raw"]["promoUv"] != "987"
    assert first["decoded_fields"]["goodsName"] == "测试商品12"
    assert records[1].data["new_goods_visitors"] == "0"
    assert records[1].data["conversion_rate"] == "0.00%"
    assert records[2].data["new_goods_visitors"] == "56"
    assert records[2].data["conversion_rate"] == "98.07%"


def test_product_collector_decodes_each_page_before_requesting_next_font() -> None:
    """两页各用不同动态字体：第 1 页必须在请求第 2 页前按当期映射立即解码。

    真实接口翻页会重新下发凭证和字体。这里模拟适配器每次 product_post 后
    切换当前解码器；若采集器先把原始行攒起来、最后统一解码，第 1 页就会
    被套上第 2 页字体而失败。该回归测试锁定「返回一页→解码一页→再翻页」。
    """

    def encode(mapping: dict[str, str], text: str) -> str:
        inverse = {digit: char for char, digit in mapping.items()}
        return "".join(inverse.get(char, char) for char in text)

    font_a = SpiderFontDecoder(FIXTURE_FONT.read_bytes())
    font_b = SpiderFontDecoder(ALT_FIXTURE_FONT.read_bytes())
    assert font_a.mapping_signature != font_b.mapping_signature

    class RotatingFontClient:
        """每次响应后切换 decoder；并记录解码时已发起的下一页请求数。"""

        def __init__(self) -> None:
            self.current = font_a
            self.calls: list[int] = []
            self.decoded_page_numbers: list[int] = []

        def product_post(self, endpoint: str, *, json_body: dict[str, Any], headers: Any = None) -> Any:
            page = json_body["pageNum"]
            self.calls.append(page)
            if page == 1:
                return _body(
                    2,
                    [
                        {
                            "goodsId": "301",
                            "goodsName": "第一页",
                            "statDate": "2026-12-27",
                            "goodsUv": encode(font_a._mapping, "12"),
                            "goodsVcr": encode(font_a._mapping, "1.25%"),
                            "goodsPv": encode(font_a._mapping, "34"),
                        }
                    ],
                )
            # 模拟第 2 页响应配套新字体：此前第 1 页必须已经完成解码。
            self.current = font_b
            return _body(
                2,
                [
                    {
                        "goodsId": "302",
                        "goodsName": "第二页",
                        "statDate": "2026-12-27",
                        "goodsUv": encode(font_b._mapping, "56"),
                        "goodsVcr": encode(font_b._mapping, "7.89%"),
                        "goodsPv": encode(font_b._mapping, "90"),
                    }
                ],
            )

        def decode_product_text(self, value: Any, *, strict: bool = False) -> Any:
            # 如果第 1 页拖到第 2 页之后再解码，这里用的会是 font_b 并报未知 PUA。
            self.decoded_page_numbers.append(len(self.calls))
            return self.current.decode_text(value, strict=strict)

    client = RotatingFontClient()
    records = ProductCollector(client=client, page_size=1).collect(_task())

    assert client.calls == [1, 2]
    # 首次解码发生在第 1 页响应之后、第 2 页请求之前。
    assert client.decoded_page_numbers[0] == 1
    assert [record.data["new_goods_visitors"] for record in records] == ["12", "56"]
    assert [record.data["conversion_rate"] for record in records] == ["1.25%", "7.89%"]
    assert [record.data["goods_pv"] for record in records] == ["34", "90"]
    assert records[0].data["decoded_fields"]["goodsPv"] == "34"
    assert records[1].data["decoded_fields"]["goodsVcr"] == "7.89%"
    for record in records:
        validate_record(record)


def test_product_collector_mapping_and_fallback_api_post() -> None:
    """无 product_post 时回退 api_post；验证解码映射、原始行保留与版本字段。"""

    client = FakeProductClient(
        {
            1: _body(
                3,
                [
                    _row("101"),
                    {
                        "goodsId": "102",
                        "goodsName": "普通商品",
                        "statDate": "2026-12-27",
                        "goodsUv": "\ue100",
                        "goodsVcr": "0.00%",
                    },
                ],
            ),
            2: _body(3, [dict(_row("103"), statDate="2026-12-28", goodsUv="\ue100")]),
        }
    )
    # 分别覆盖带 product_post 的主路径和只有 api_post 的离线替身回退。
    records = ProductCollector(client=client, page_size=2).collect(_task())
    assert len(records) == 3
    assert [call["body"]["pageNum"] for call in client.calls] == [1, 2]
    first = records[0]
    assert first.data["new_goods_visitors"] == "1,234"
    assert first.data["conversion_rate"] == "12.35%"
    assert first.data["goods_pv"] == "12,345"
    assert first.data["goods_name"] == "商品12"
    assert first.data["decoded_fields"] == {
        "goodsName": "商品12",
        "goodsUv": "1,234",
        "goodsVcr": "12.35%",
        "goodsPv": "12,345",
        "extraMetrics.gmv": "1,234.56",
    }
    assert first.data["raw"]["goodsUv"] == "\ue101,\ue102\ue103\ue104"
    assert first.business_key == {"shop_id": "SHOP_001", "goods_id": "101"}
    assert records[1].data["new_goods_visitors"] == "0"
    assert records[2].data["stat_date"] == "2026-12-28"

    captured: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    class ApiPostOnly:
        def api_post(self, endpoint: str, *, json_body: dict[str, Any], headers: Any = None) -> Any:
            captured.append((endpoint, deepcopy(json_body), dict(headers or {})))
            return _body(1, [{"goodsId": "201", "statDate": "2026-12-27", "goodsUv": "\ue101\ue102", "goodsVcr": "\ue101.\ue102%"}])

        def decode_product_text(self, value: Any, *, strict: bool = False) -> Any:
            return _fake_decode(value, strict=strict)

    fallback = ProductCollector(client=ApiPostOnly()).collect(_task())
    assert len(fallback) == 1
    assert fallback[0].data["new_goods_visitors"] == "12"
    assert fallback[0].data["conversion_rate"] == "1.2%"
    assert captured[0][0] == PRODUCT_DETAIL_URL
    assert captured[0][2] == {"origin": PRODUCT_ORIGIN}


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"goodsUv": "\ue999"}, "私用区"),
        ({"goodsUv": "12.5"}, "不是非负整数"),
        ({"goodsVcr": "abc"}, "不是有效百分比"),
    ],
)
def test_product_collector_rejects_undecoded_or_invalid_metrics(
    overrides: dict[str, str], match: str
) -> None:
    pages = {1: _body(1, [dict(_row("101"), **overrides)])}
    with pytest.raises(ValueError, match=match):
        ProductCollector(client=FakeProductClient(pages)).collect(_task())


def test_product_collector_rejects_missing_required_metric() -> None:
    row = _row("101")
    row.pop("goodsVcr")
    with pytest.raises(ValueError, match="缺少字段"):
        ProductCollector(client=FakeProductClient({1: _body(1, [row])})).collect(_task())


def test_product_collector_default_request_uses_page_size_50() -> None:
    """未显式传 page_size 时，商品明细首屏请求携带接口允许的最大值 50。"""

    client = FakeProductClient({1: _body(0, [])})

    collector = ProductCollector(client=client)
    assert collector.page_size == 50
    assert collector.collect(_task()) == []
    assert len(client.calls) == 1
    assert client.calls[0]["body"]["pageNum"] == 1
    assert client.calls[0]["body"]["pageSize"] == 50


def test_product_collector_caps_page_size_at_50() -> None:
    """显式传入超过接口上限的 page_size 时，请求体只能发送 50。"""

    client = FakeProductClient({1: _body(0, [])})
    collector = ProductCollector(client=client, page_size=100)

    assert collector.page_size == 50
    assert collector.collect(_task()) == []
    assert client.calls[0]["body"]["pageSize"] == 50


def test_product_collector_keeps_first_occurrence_for_cross_page_duplicates() -> None:
    """连续重叠页全部请求完：重复 goods_id 只留首条，不重复的后续商品全保留。"""

    pages = {
        1: _body(6, [_row("101"), _row("102", uv="\ue101\ue102")]),
        2: _body(6, [_row("102", uv="\ue109\ue109"), _row("103")]),
        3: _body(6, [_row("103"), _row("104")]),
    }
    client = FakeProductClient(pages)
    records = ProductCollector(client=client, page_size=2).collect(_task())

    assert [call["body"]["pageNum"] for call in client.calls] == [1, 2, 3]
    assert [record.data["goods_id"] for record in records] == ["101", "102", "103", "104"]
    assert records[1].data["new_goods_visitors"] == "12"
    assert len({record.business_key["goods_id"] for record in records}) == 4
    for record in records:
        validate_record(record)


def test_product_collector_rejects_total_count_mismatch() -> None:
    pages = {1: _body(5, [_row("101")])}
    with pytest.raises(RuntimeError, match="不一致"):
        ProductCollector(client=FakeProductClient(pages), page_size=2).collect(_task())


def test_product_collector_rejects_missing_total_marker() -> None:
    """totalNum 缺失时不能无校验地接受结果，分页完整性必须可证明。"""

    client = FakeProductClient({1: {"success": True, "result": {"goodsDetailList": []}}})
    with pytest.raises(RuntimeError, match="缺少 totalNum"):
        ProductCollector(client=client).collect(_task())


def test_product_collector_rejects_page_count_mismatch_even_when_rows_equal_total() -> None:
    """一页异常塞满 2 条且等于 totalNum 时，仍须发现 pageSize=1 应有 2 个数据页。"""

    client = FakeProductClient({1: _body(2, [_row("101"), _row("102")])})
    with pytest.raises(RuntimeError, match="商品总成交分页页数与 totalNum 不一致"):
        ProductCollector(client=client, page_size=1).collect(_task())


def test_product_collector_requires_client_and_valid_result() -> None:
    with pytest.raises(RuntimeError, match="需要注入"):
        ProductCollector().collect(_task())
    client = FakeProductClient({1: {"success": True, "result": {"totalNum": 0, "goodsDetailList": []}}})
    assert ProductCollector(client=client).collect(_task()) == []
    bad_client = FakeProductClient({1: {"success": True, "result": {}}})
    with pytest.raises(RuntimeError, match="goodsDetailList"):
        ProductCollector(client=bad_client).collect(_task())


def test_spider_font_decoder_matches_real_font_and_rejects_unknown_chars() -> None:
    """真实字体样例应识别 10 个字形；顺序经本地目视确认，避免把错误映射写库。"""

    decoder = SpiderFontDecoder(FIXTURE_FONT.read_bytes())
    assert decoder.mapping_size == 10
    chars_by_codepoint = [chr(cp) for cp in (0xE4D8, 0xE547, 0xE55B, 0xE6A8, 0xE762, 0xE82B, 0xE87D, 0xE8C7, 0xEC62, 0xEDF0)]
    assert decoder.decode_text("".join(chars_by_codepoint)) == "7813069524"
    assert decoder.decode_text("合计" + chr(0xE4D8) + "元", strict=True) == "合计7元"
    assert decoder.decode_text(chr(0xE000), strict=False) == chr(0xE000)
    with pytest.raises(SpiderFontError, match="未映射"):
        decoder.decode_text(chr(0xE000), strict=True)


@pytest.mark.parametrize("raw", [b"", b"not a font", b"\x00\x01\x00\x00truncated"])
def test_spider_font_decoder_rejects_invalid_ttf(raw: bytes) -> None:
    with pytest.raises(SpiderFontError):
        SpiderFontDecoder(raw)


def test_browser_marketing_decode_without_decoder_preserves_plain_and_rejects_pua() -> None:
    adapter = BrowserMarketingClient(object(), cdp_url="http://127.0.0.1:9222")
    assert adapter.decode_product_text("0.00%") == "0.00%"
    with pytest.raises(MarketingAuthError, match="解码器"):
        adapter.decode_product_text("\ue000", strict=True)
    adapter._product_decoder = SpiderFontDecoder(FIXTURE_FONT.read_bytes())
    assert adapter.decode_product_text(chr(0xE4D8) + "." + chr(0xE762) + "0%") == "7.00%"


def test_browser_marketing_product_post_reinjects_fresh_auth_on_api_error(monkeypatch) -> None:
    """业务失败后应清掉旧字体、取新凭证并把同一个值写入头和请求体。"""

    class FakeHttpClient:
        retry_backoff_ms = (0,)

        def __init__(self) -> None:
            self.anti: Any = None
            self.calls: list[dict[str, Any]] = []

        def apply_anti_content(self, anti: Any) -> None:
            self.anti = anti

        def clear_anti_content(self) -> None:
            self.anti = None

        def request(self, method: str, path: str, *, json: dict[str, Any], headers: dict[str, Any], **kwargs: Any) -> Any:
            self.calls.append(
                {
                    "method": method,
                    "path": path,
                    "json": deepcopy(json),
                    "headers": deepcopy(headers),
                    "anti": self.anti,
                }
            )
            return "failed" if len(self.calls) == 1 else "success"

        def parse_response(self, response: Any) -> Any:
            if response == "failed":
                raise PddApiError("模拟凭证过期", code=54001, body={"error_code": 54001})
            return {"success": True, "result": {"ok": 1}}

    http = FakeHttpClient()
    adapter = BrowserMarketingClient(
        http, cdp_url="http://127.0.0.1:9222", request_interval_ms=(0, 0)
    )
    auths = [
        _ProductAuth(
            value="anti-fresh-1",
            headers={
                "origin": PRODUCT_ORIGIN,
                "referer": "https://mms.pinduoduo.com/sycm/goods_effect",
                "x-custom": "first",
            },
            font=object(),
            captured_at=1.0,
        ),
        _ProductAuth(
            value="anti-fresh-2",
            headers={
                "origin": PRODUCT_ORIGIN,
                "referer": "https://mms.pinduoduo.com/sycm/goods_effect",
                "x-custom": "second",
            },
            font=object(),
            captured_at=2.0,
        ),
    ]
    monkeypatch.setattr(adapter, "_capture_product_auth", lambda: auths.pop(0))
    original = {"startDate": "2026-12-27", "pageNum": 1, "pageSize": 10}

    parsed = adapter.product_post(
        PRODUCT_DETAIL_URL,
        json_body=original,
        headers={"origin": PRODUCT_ORIGIN, "referer": "https://mms.pinduoduo.com/sycm/goods_effect"},
    )

    assert parsed == {"success": True, "result": {"ok": 1}}
    assert original == {"startDate": "2026-12-27", "pageNum": 1, "pageSize": 10}
    assert len(http.calls) == 2
    for index, call in enumerate(http.calls, start=1):
        fresh = f"anti-fresh-{index}"
        assert call["method"] == "POST"
        assert call["path"] == PRODUCT_DETAIL_URL
        assert call["json"]["crawlerInfo"] == fresh
        assert call["anti"].value == fresh
        assert call["anti"].extra_headers["x-custom"] == ("first" if index == 1 else "second")
        assert call["headers"]["origin"] == PRODUCT_ORIGIN
        assert call["headers"]["referer"] == "https://mms.pinduoduo.com/sycm/goods_effect"
    assert adapter._product_decoder is None


def test_browser_marketing_product_post_selects_matching_font_among_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首请求后页面可能重试并加载另一份字体；按响应 PUA 选择正确候选。"""

    correct = SpiderFontDecoder(FIXTURE_FONT.read_bytes())
    wrong = SpiderFontDecoder(ALT_FIXTURE_FONT.read_bytes())

    def encode(decoder: SpiderFontDecoder, text: str) -> str:
        inverse = {digit: char for char, digit in decoder._mapping.items()}
        return "".join(inverse.get(char, char) for char in text)

    parsed = {
        "success": True,
        "result": {
            "totalNum": 1,
            "goodsDetailList": [
                {
                    "goodsId": "401",
                    "goodsName": "中文商品",
                    "goodsUv": encode(correct, "128"),
                    "goodsVcr": encode(correct, "9.80%"),
                    "goodsPv": encode(correct, "2,345"),
                }
            ],
        },
    }

    class FakeHttpClient:
        auto_persist = False
        retry_backoff_ms = (0,)

        def __init__(self, response: Any) -> None:
            self.response = response
            self.anti: Any = None

        def apply_anti_content(self, anti: Any) -> None:
            self.anti = anti

        def clear_anti_content(self) -> None:
            self.anti = None

        def request(self, method: str, path: str, **kwargs: Any) -> Any:
            return self.response

        def parse_response(self, response: Any) -> Any:
            return response

    # 首候选故意是错误字体，正确字体在候选列表中排第二。旧实现只取最后
    # 捕获的一份并直接绑定，会解码出错误数字或遇未知 PUA；现在必须用
    # 响应实际私用区码点验证并选择唯一完整可解的 correct。
    http = FakeHttpClient(parsed)
    adapter = BrowserMarketingClient(
        http, cdp_url="http://127.0.0.1:9222", request_interval_ms=(0, 0)
    )
    auth = _ProductAuth(
        value="anti-product",
        headers={"origin": PRODUCT_ORIGIN, "referer": "https://mms.pinduoduo.com/sycm/goods_effect"},
        font=wrong,
        fonts=(wrong, correct),
        captured_at=1.0,
    )
    monkeypatch.setattr(adapter, "_capture_product_auth", lambda: auth)

    returned = adapter.product_post(PRODUCT_DETAIL_URL, json_body={"pageNum": 1, "pageSize": 10})

    assert returned is parsed
    assert adapter._product_decoder is correct
    assert adapter.decode_product_text(parsed["result"]["goodsDetailList"][0]["goodsUv"], strict=True) == "128"
    assert adapter.decode_product_text(parsed["result"]["goodsDetailList"][0]["goodsPv"], strict=True) == "2,345"

    # 所有候选都不能完整覆盖响应时必须显式失败，绝不能用错误字体猜测数字。
    only_wrong = BrowserMarketingClient(
        http, cdp_url="http://127.0.0.1:9222", request_interval_ms=(0, 0)
    )
    wrong_auth = _ProductAuth(
        value="anti-product",
        headers={"origin": PRODUCT_ORIGIN},
        font=wrong,
        fonts=(wrong,),
        captured_at=1.0,
    )
    monkeypatch.setattr(only_wrong, "_capture_product_auth", lambda: wrong_auth)
    with pytest.raises(MarketingAuthError, match="不配套"):
        only_wrong.product_post(PRODUCT_DETAIL_URL, json_body={"pageNum": 1})


def test_sanitize_product_headers_keeps_origin_referer_and_drops_transport_headers() -> None:
    adapter = BrowserMarketingClient(object(), cdp_url="http://127.0.0.1:9222")
    raw = {
        "Origin": PRODUCT_ORIGIN,
        "Referer": "https://mms.pinduoduo.com/sycm/goods_effect",
        "Cookie": "secret-cookie",
        "Anti-Content": "secret-anti",
        "Content-Length": "100",
        "Host": "mms.pinduoduo.com",
        "Accept-Encoding": "gzip",
        "X-Custom": "keep",
    }
    cleaned = adapter._sanitize_product_headers(raw)
    assert cleaned == {
        "origin": PRODUCT_ORIGIN,
        "referer": "https://mms.pinduoduo.com/sycm/goods_effect",
        "x-custom": "keep",
    }
