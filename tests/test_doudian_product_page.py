"""离线核对商品详情、审核轮询和中断恢复，避免送审后重复创建商品。"""

# Mock 模拟浏览器返回，避免测试依赖外网或真实商品。
from unittest.mock import MagicMock

# pytest 的临时目录隔离本机回执，monkeypatch 将所有外部读写替换成模拟对象。
import pytest

from common.feishu import FeishuApiError
from common.taskhub.lease import LeaseLost
from doudian.publish import auto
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


def test_review_waits_for_exit_and_visible_detail(monkeypatch):
    monkeypatch.setattr("doudian.publish.auto.DoudianClient", MagicMock())
    sleep = MagicMock()
    monkeypatch.setattr("doudian.publish.auto.time.sleep", sleep)
    context, seller, loader = MagicMock(), MagicMock(), MagicMock()
    pending = {"code": 0, "data": [{"product_id": "123", "publish_status": 0}]}
    absent = {"code": 0, "data": []}
    seller.evaluate.side_effect = [pending, TimeoutError(), pending, absent, absent]
    response = context.new_page.return_value.expect_response.return_value.__enter__.return_value.value
    invalid = {"status_code": 0, "fallback_page": {"status": 1}}
    visible = {"status_code": 0, "promotion_h5": {"basic_info_data": {
        "product_id": "123", "title_info": {"title": "测试商品"}}}}
    response.json.side_effect = [invalid, invalid, visible]
    report = {"商品ID": "123", "商品链接": "link", "block": []}
    _verify_product_page(context, report, seller)
    assert not report["block"] and report["商品核验"] == "详情可见"
    assert sleep.call_count == 4 and seller.evaluate.call_count == 5
    _writeback_feishu(report, loader=loader, record_id="rec", do_submit=True,
                      update_feishu=True, log=MagicMock())
    assert loader.update_publish_status.call_args.kwargs["status"] == "已上架"


def test_pending_timeout_or_unavailable_never_publishes(monkeypatch):
    monkeypatch.setattr("doudian.publish.auto.DoudianClient", MagicMock())
    monkeypatch.setattr("doudian.publish.auto.time.sleep", MagicMock())
    for still_pending in (True, False):
        context, seller, loader = MagicMock(), MagicMock(), MagicMock()
        context.new_page.return_value.expect_response.side_effect = TimeoutError()
        pending = {"code": 0, "data": [{"product_id": "123", "publish_status": 0}]}
        seller.evaluate.side_effect = [pending] + [pending if still_pending else {"code": 0, "data": []}] * 60
        report = {"商品ID": "123", "商品链接": "link", "block": []}
        _verify_product_page(context, report, seller)
        assert report["block"] and "驳回" not in str(report["block"])
        assert seller.evaluate.call_count == (61 if still_pending else 4)
        _writeback_feishu(report, loader=loader, record_id="rec", do_submit=True,
                          update_feishu=True, log=MagicMock())
        fields = loader.update_publish_status.call_args.kwargs
        assert fields["product_id"] == "123" and fields["status"] == "数据异常"


@pytest.fixture
def submitted_product(tmp_path, monkeypatch):
    """用真实编排串起两轮执行，仅模拟浏览器、平台和存储接口。"""
    monkeypatch.setattr(auto, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(auto, "_verify_publish_shop", MagicMock())
    monkeypatch.setattr(auto, "prepare_product_assets", MagicMock(return_value=tmp_path))
    monkeypatch.setattr(auto, "DoudianBrowserRiskSession", MagicMock())
    monkeypatch.setattr(auto, "write_one_published_to_db", MagicMock(return_value={}))
    monkeypatch.setattr(auto, "collect_spec_rows_from_product", MagicMock(return_value=[]))
    monkeypatch.setattr(auto, "publish_product", MagicMock(return_value={
        "商品ID": "123", "商品链接": auto.build_product_link("123"), "block": [],
    }))
    product = {"记录id": "recTest", "上架状态": "待上架", "shop": "测试店",
               "上架属性": {"品牌": "测试"}, "规格模板_list": {"测试": {}}}
    loader = MagicMock(app_token="test-app", product_table="test-table")
    loader.get_product_record.return_value = {"fields": {}}
    return product, loader


@pytest.mark.parametrize("reason", [
    "类目核验失败：必填属性「材质」缺少可提交的值",
    "类目核验失败：销售规格「颜色分类」未匹配标准值",
])
def test_preflight_error_survives_feishu_timeout(submitted_product, reason):
    # 失败回写只更新原记录，网络重试不能再次执行发布，更不能写入已上架商品库。
    product, loader = submitted_product
    auto.publish_product.return_value = {"block": [reason]}
    loader.update_publish_status.side_effect = [auto.RequestException("模拟超时"), None]
    result = auto.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert result["block"] == [reason]
    assert loader.update_publish_status.call_count == 2
    loader.update_publish_status.assert_called_with("recTest", status="数据异常", remark=reason)
    auto.publish_product.assert_called_once()
    loader.client.update_record.assert_not_called()
    auto.write_one_published_to_db.assert_not_called()


@pytest.mark.parametrize("nested", [None, "recExisting"])
def test_prepared_task_keeps_record_id_for_preflight_writeback(monkeypatch, nested):
    from apps import doudian_publish

    publish = MagicMock(return_value={"block": ["类目核验失败"]})
    monkeypatch.setattr(doudian_publish, "ensure_run_log", MagicMock())
    monkeypatch.setattr(doudian_publish, "publish_from_task_params", publish)
    product = {"上架属性": {"品牌": "测试"}}
    if nested:
        product["记录id"] = nested
    result = doudian_publish.run({"prepared_upstream_task_id": "test", "record_id": "recTop",
                                  "task_param": product, "ensure_login": False, "do_submit": False})
    assert result["ok"] is False
    assert auto._record_id_of(publish.call_args.args[0]) == (nested or "recTop")
    assert product.get("记录id") == nested


def test_interrupted_review_recovers_same_product_from_feishu(submitted_product, monkeypatch):
    product, loader = submitted_product

    def interrupt(*args):
        # 首次打开买家页时，飞书应已有可跨设备复查的回执，尚未写入成功状态和时间。
        loader.client.update_record.assert_called_once()
        app, table, rid, fields = loader.client.update_record.call_args.args
        assert (app, table, rid) == ("test-app", "test-table", "recTest")
        assert fields["商品ID"] == "123"
        assert fields["商品链接"]["link"] == auto.build_product_link("123")
        assert "待核验" in fields["备注"] and "上架时间" not in fields and "上架状态" not in fields
        loader.get_product_record.return_value = {"fields": {"商品ID": [{"text": fields["商品ID"]}]}}
        loader.update_publish_status.assert_not_called()
        auto.write_one_published_to_db.assert_not_called()
        raise LeaseLost("测试任务中断")

    monkeypatch.setattr(auto, "_verify_product_page", interrupt)
    with pytest.raises(LeaseLost):
        auto.publish_from_task_params(product, loader=loader, browser=MagicMock())
    # 模拟另一台设备拿到旧参数，不能重新上传素材或创建第二件商品。
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    monkeypatch.setattr(auto, "_verify_product_page", _verify_product_page)
    report = auto.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["reconciled"] and report["商品ID"] == "123"
    auto.publish_product.assert_called_once()
    auto.prepare_product_assets.assert_called_once()
    assert loader.update_publish_status.call_args.kwargs["status"] == "已上架"
    auto.write_one_published_to_db.assert_called_once()


def test_receipt_write_failure_blocks_and_recovers_locally(submitted_product, monkeypatch):
    product, loader = submitted_product
    loader.client.update_record.side_effect = FeishuApiError("模拟飞书不可用")
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    report = auto.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["block"] and "123" in report["block"][0]
    assert loader.client.update_record.call_count == 3
    auto._buyer_detail_state.assert_not_called()
    auto.write_one_published_to_db.assert_not_called()

    # 飞书恢复时，原记录仍没有商品 ID，本机回执应先补写再复查。
    loader.client.update_record.side_effect = None
    report = auto.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["reconciled"] and report["商品ID"] == "123"
    auto.publish_product.assert_called_once()
    assert loader.client.update_record.call_count == 4
    auto.write_one_published_to_db.assert_called_once()


@pytest.mark.parametrize("do_submit,update_feishu", [(False, True), (True, False)])
def test_receipt_respects_publish_flags(submitted_product, monkeypatch, do_submit, update_feishu):
    product, loader = submitted_product
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    auto.publish_from_task_params(product, loader=loader, browser=MagicMock(),
                                  do_submit=do_submit, update_feishu=update_feishu)
    loader.client.update_record.assert_not_called()
    loader.update_publish_status.assert_not_called()


def test_force_republish_saves_new_product_instead_of_rechecking_old_one(submitted_product, monkeypatch):
    product, loader = submitted_product
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    report = auto.publish_from_task_params(
        {**product, "商品ID": "100", "_force_republish": True}, loader=loader, browser=MagicMock(),
    )
    assert report["商品ID"] == "123" and not report.get("reconciled")
    assert loader.client.update_record.call_args.args[-1]["商品ID"] == "123"
    auto.publish_product.assert_called_once()
