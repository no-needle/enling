"""消费者详情页的 HTTP 成功不能代替实际商品信息。"""

# Mock 模拟浏览器返回，避免测试依赖外网或真实商品。
from unittest.mock import MagicMock

from doudian.publish.auto import _verify_product_page


def test_detail_requires_matching_product():
    context = MagicMock()
    page = context.new_page.return_value
    response = page.expect_response.return_value.__enter__.return_value.value
    for info, fallback, expected in [
        ({"product_id": "123", "title_info": {"title": "储奶袋"}}, {}, "详情可见"),
        ({"product_id": "456", "title_info": {"title": "其他"}}, {}, "待核验"),
        ({}, {"status": 1}, "商品已失效"),
    ]:
        response.json.return_value = {"status_code": 0, "fallback_page": fallback,
                                      "promotion_h5": {"basic_info_data": info}}
        report = {"商品ID": "123", "block": []}
        _verify_product_page(context, report)
        assert report["商品核验"] == expected
        assert bool(report["block"]) == (expected != "详情可见")
    assert page.close.call_count == 3


def test_timeout_never_means_rejection():
    context = MagicMock()
    context.new_page.return_value.expect_response.side_effect = TimeoutError()
    report = {"商品ID": "123", "block": []}
    _verify_product_page(context, report)
    assert report["商品核验"] == "待核验"
    assert report["block"]
