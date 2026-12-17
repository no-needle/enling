"""消费者详情页的 HTTP 成功不能代替实际商品信息。"""

# Mock 模拟浏览器返回，避免测试依赖外网或真实商品。
from unittest.mock import MagicMock

from doudian.publish.auto import _verify_product_page, _pending_review, _writeback_feishu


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
        assert report.get("买家页状态", report["商品核验"]) == expected
        assert bool(report["block"]) == (expected != "详情可见")
    assert page.close.call_count == 3


def test_timeout_never_means_rejection():
    context = MagicMock()
    context.new_page.return_value.expect_response.side_effect = TimeoutError()
    report = {"商品ID": "123", "block": []}
    _verify_product_page(context, report)
    assert report["block"] and "驳回" not in str(report["block"])


def test_pending_checks_exact_id_across_pages():
    page, client = MagicMock(), MagicMock()
    page.evaluate.side_effect = [
        {"code": 0, "total": 21, "data": [{"product_id": "1234", "publish_status": 0}]},
        {"code": 0, "total": 21, "data": [{"product_id": "123", "publish_status": 0}]},
    ]
    assert _pending_review(page, client, "123")
    assert page.evaluate.call_count == 2
    page.evaluate.side_effect = [{"code": 0, "data": [{"product_id": "123", "publish_status": 2}]}]
    assert not _pending_review(page, client, "123")


def test_review_is_success_only_on_matching_product(monkeypatch):
    monkeypatch.setattr("doudian.publish.auto.DoudianClient", MagicMock())
    context, seller, loader = MagicMock(), MagicMock(), MagicMock()
    context.new_page.return_value.expect_response.side_effect = TimeoutError()
    seller.evaluate.return_value = {"code": 0, "data": [{"product_id": "123", "publish_status": 0}]}
    for pid in ("123", "456"):
        report = {"商品ID": pid, "商品链接": "link", "block": []}
        _verify_product_page(context, report, seller)
        assert not report.get("skipped")
        assert bool(report["block"]) == (pid == "456")
        _writeback_feishu(report, loader=loader, record_id="rec", do_submit=True,
                          update_feishu=True, log=MagicMock())
        fields = loader.update_publish_status.call_args.kwargs
        assert fields["product_id"] == pid
        if pid == "123":
            assert fields["status"] == "已上架" and "审核中" in fields["remark"]
        else:
            assert fields["status"] == "数据异常"
