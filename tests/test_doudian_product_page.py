"""离线核对商品详情、审核轮询和中断恢复，避免送审后重复创建商品。"""

# Mock 模拟浏览器返回，避免测试依赖外网或真实商品。
from unittest.mock import MagicMock

# pytest 的临时目录隔离本机回执，monkeypatch 将所有外部读写替换成模拟对象。
import pytest

from taskhub_feishu import FeishuApiError
from taskhub_gateway.lease import LeaseLost
from domains.doudian_publishing import auto
from applications.doudian_publish.src import workflow
from domains.doudian_publishing.auto import verify_product_page, _pending_review, writeback_feishu


def test_detail_requires_matching_product():
    context = MagicMock()
    page = context.new_page.return_value
    response = page.expect_response.return_value.__enter__.return_value.value
    for info, fallback, expected in [
        ({"product_id": "123", "title_info": {"title": "储奶袋"}}, {}, "详情可见"),
        ({"product_id": "123", "title_info": {"title": "  "}}, {}, "待核验"),
        ({"product_id": "456", "title_info": {"title": "其他"}}, {}, "待核验"),
        ({"product_id": "456"}, {"status": 1}, "待核验"),
        ({}, {"status": 1}, "商品已失效"),
    ]:
        response.json.return_value = {"status_code": 0, "fallback_page": fallback,
                                      "promotion_h5": {"basic_info_data": info}}
        report = {"商品ID": "123", "block": []}
        assert auto._buyer_detail_state(context, report) == expected
        assert report["买家页状态"] == expected
    assert page.close.call_count == 5


def test_timeout_never_means_rejection(monkeypatch):
    monkeypatch.setattr(auto, "DoudianClient", MagicMock())
    monkeypatch.setattr(auto.time, "sleep", MagicMock())
    context = MagicMock()
    context.new_page.return_value.expect_response.side_effect = TimeoutError()
    report = {"商品ID": "123", "block": []}
    seller = MagicMock()
    seller.evaluate.return_value = {"code": 0, "data": []}
    verify_product_page(context, report, seller)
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


@pytest.mark.parametrize("response", [
    {"code": 0, "total": 2, "data": []},
    {"code": 0, "total": 2, "data": [{"product_id": "999", "publish_status": 0}]},
    {"code": 0, "total": -1, "data": []},
    {"code": 0, "data": [{"product_id": "123"}]},
    {"code": 0, "data": [{"publish_status": 0}]},
    {"code": 0, "st": 1, "data": []},
])
def test_incomplete_review_response_is_not_approval(response):
    # 缺行、缺字段和业务错误都不能作为商品已退出审核列表的依据。
    seller = MagicMock()
    seller.evaluate.return_value = response
    with pytest.raises(ValueError):
        _pending_review(seller, MagicMock(), "123")


def test_review_waits_for_exit_and_visible_detail(monkeypatch):
    monkeypatch.setattr("domains.doudian_publishing.auto.DoudianClient", MagicMock())
    sleep = MagicMock()
    monkeypatch.setattr("domains.doudian_publishing.auto.time.sleep", sleep)
    context, seller, loader = MagicMock(), MagicMock(), MagicMock()
    pending = {"code": 0, "data": [{"product_id": "123", "publish_status": 0}]}
    absent = {"code": 0, "data": []}
    # 第一次退出审核列表时买家页还不可见，会额外查一次驳回记录。
    seller.evaluate.side_effect = [pending, TimeoutError(), pending, absent, absent, absent]
    response = context.new_page.return_value.expect_response.return_value.__enter__.return_value.value
    invalid = {"status_code": 0, "fallback_page": {"status": 1}}
    visible = {"status_code": 0, "promotion_h5": {"basic_info_data": {
        "product_id": "123", "title_info": {"title": "测试商品"}}}}
    response.json.side_effect = [invalid] * 4 + [visible]
    report = {"商品ID": "123", "商品链接": "link", "block": []}
    verify_product_page(context, report, seller)
    assert not report["block"] and report["商品核验"] == "详情可见"
    assert sleep.call_count == 4 and seller.evaluate.call_count == 5
    writeback_feishu(report, loader=loader, record_id="rec", do_submit=True,
                      update_feishu=True, log=MagicMock())
    fields = loader.update_publish_status.call_args.kwargs
    assert fields["status"] == "已上架" and fields["product_id"] == "123"
    assert fields["product_link"] == auto.build_product_link("123")


def test_pending_timeout_or_unavailable_never_publishes(monkeypatch):
    monkeypatch.setattr("domains.doudian_publishing.auto.DoudianClient", MagicMock())
    monkeypatch.setattr("domains.doudian_publishing.auto.time.sleep", MagicMock())
    for still_pending in (True, False):
        context, seller, loader = MagicMock(), MagicMock(), MagicMock()
        context.new_page.return_value.expect_response.side_effect = TimeoutError()
        pending = {"code": 0, "data": [{"product_id": "123", "publish_status": 0}]}
        seller.evaluate.side_effect = [pending] + [pending if still_pending else {"code": 0, "data": []}] * 60
        report = {"商品ID": "123", "商品链接": "link", "block": []}
        verify_product_page(context, report, seller)
        assert report["block"] and "驳回" not in str(report["block"])
        assert seller.evaluate.call_count == (60 if still_pending else 7)
        writeback_feishu(report, loader=loader, record_id="rec", do_submit=True,
                          update_feishu=True, log=MagicMock())
        fields = loader.update_publish_status.call_args.kwargs
        assert fields["status"] == ("审核中" if still_pending else "数据异常")
        assert not {"product_id", "product_link", "publish_time_ms"} & fields.keys()
        assert "123" not in fields["remark"] and "link" not in fields["remark"]


def test_visible_detail_skips_review(monkeypatch):
    # 买家已能看到目标商品时，不依赖商家列表同步或登录态。
    monkeypatch.setattr(auto, "DoudianClient", MagicMock())
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    report = {"商品ID": "123", "block": []}
    verify_product_page(MagicMock(), report, None)
    assert not report["block"] and report["商品核验"] == "详情可见"
    auto.DoudianClient.assert_not_called()


def _mocked_business(job, payload):
    # 模拟浏览器仅在本进程生效，业务单测直接调用入口，真实子进程由独立部署测试覆盖。
    from importlib import import_module  # 仍执行实际的应用编排，不把模拟凭据传给外部进程。
    return import_module(f"applications.{job}.main").run(payload)


@pytest.fixture
def submitted_product(tmp_path, monkeypatch):
    """用真实编排串起两轮执行，仅模拟浏览器、平台和存储接口。"""
    monkeypatch.setattr(auto, "_mode_client", lambda: None)  # 隔离开发机上的真实网关。
    monkeypatch.setattr(auto, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(auto, "verify_publish_shop", MagicMock())
    monkeypatch.setattr(auto, "DoudianClient", MagicMock())
    monkeypatch.setattr(auto, "_pending_review", MagicMock(return_value=False))
    monkeypatch.setattr(auto.time, "sleep", MagicMock())
    monkeypatch.setattr(workflow, "prepare_product_assets", MagicMock(return_value=tmp_path))
    monkeypatch.setattr(workflow, "DoudianBrowserRiskSession", MagicMock())
    monkeypatch.setattr(auto, "write_one_published_to_db", MagicMock(return_value={}))
    monkeypatch.setattr(auto, "collect_spec_rows_from_product", MagicMock(return_value=[]))
    monkeypatch.setattr(workflow, "publish_product", MagicMock(return_value={
        "商品ID": "123", "商品链接": auto.build_product_link("123"), "block": [],
    }))
    product = {"记录id": "recTest", "上架状态": "待上架", "shop": "测试店",
               "上架属性": {"品牌": "测试"}, "规格模板_list": {"测试": {}}}
    loader = MagicMock(app_token="test-app", product_table="test-table")
    loader.get_product_record.return_value = {"fields": {}}
    return product, loader


def test_channel_switch_reuses_review_and_receipt(submitted_product, monkeypatch):
    """模拟网页返回商品编号，核验中断后再执行也只能复查同一个商品。"""
    from applications.doudian_publish.src import _browser_publish as web

    product, loader = submitted_product
    browser = MagicMock()
    workflow.publish_product.return_value = {
        "block": ["非官方途径"], "risk_blocked": True, "ok": [], "_web_form": {"title": "测试"},
    }
    submit = MagicMock(return_value="456")
    monkeypatch.setattr(web, "_publish_page", submit)
    check = MagicMock(side_effect=RuntimeError("模拟中断"))
    monkeypatch.setattr(auto, "verify_product_page", check)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="模拟中断"):
            workflow.publish_from_task_params(product, loader=loader, browser=browser)
    assert check.call_count == 2
    assert check.call_args.args[1]["商品ID"] == "456"
    assert "_web_form" not in workflow.publish_product.return_value
    submit.assert_called_once()
    workflow.publish_product.assert_called_once()


@pytest.mark.parametrize("body, expected", [
    ({"code": 10013, "msg": "疑似通过非官方途径发品"}, True),
    ({"code": 10013, "msg": "疑似通过非官方途径操作，平台严禁使用非正规技术手段模拟发品"}, False),
    ({"code": 10013, "msg": "颜色分类不支持自定义"}, False),
    ({"code": 10013, "msg": "非官方途径，请验证"}, False),
    ({"code": 10013, "msg": "非官方途径", "data": {"product_id": "123"}}, False),
    ({"code": 0, "msg": "非官方途径"}, False),
])
def test_browser_refusal_requires_unambiguous_response(body, expected):
    import json  # 模拟网页 XHR 的响应文本。
    from applications.doudian_publish.src._browser_publish import _channel_refused

    assert _channel_refused({"status": 200, "text": json.dumps(body)}) is expected
    assert not _channel_refused({"status": 500, "text": json.dumps(body)})
    assert not _channel_refused({"status": 200, "text": "not json"})


def test_publish_header_excludes_badges():
    from applications.doudian_publish.src import _browser_publish as web

    page = MagicMock()
    def locate(selector):
        loc = MagicMock()
        loc.first = loc
        loc.count.return_value = 0 if "captcha" in selector else 1
        loc.inner_text.return_value = ("测试旗舰店" if "shopTitle" in selector and "userName" in selector
                                       else "测试旗舰店\n旗舰店\n正常营业")
        loc.all_inner_texts.return_value = [loc.inner_text.return_value]
        return loc
    page.locator.side_effect = locate
    assert web.read_current_shop_name(page) == "测试旗舰店"
    web._guard(page, "测试旗舰店")
    with pytest.raises(ValueError, match="任务店铺=测试店，网页店铺=测试旗舰店"):
        web._guard(page, "测试店")


def test_publish_header_waits_for_stable_match(monkeypatch):
    from applications.doudian_publish.src import _browser_publish as web

    page = MagicMock()
    page.locator.return_value.count.return_value = 0
    names = iter(["", "测试店", "其他店", "测试店", "测试店"])
    monkeypatch.setattr(web, "read_current_shop_name", lambda _: next(names))
    web._guard(page, "测试店")
    assert page.wait_for_timeout.call_count == 4


def test_browser_uncertain_click_blocks_replay(tmp_path, monkeypatch):
    from applications.doudian_publish.src import _browser_publish as web

    page = MagicMock()
    monkeypatch.setattr(web, "read_current_shop_name", lambda _: "测试店")
    page.locator.return_value.count.return_value = 0
    receipt = tmp_path / "receipt"
    response = page.expect_response.return_value.__enter__.return_value.value
    response.status = 200
    response.json.return_value = {"code": 0, "data": {}}
    with pytest.raises(ValueError, match="勿重复发布"):
        web._submit_page(page, "测试店", receipt)
    with pytest.raises(FileExistsError):
        web._submit_page(page, "测试店", receipt)
    assert receipt.read_text() == "browser-pending"
    clicks = page.get_by_role.return_value.click.call_args_list
    assert sum(not call.kwargs.get("trial") for call in clicks) == 1


def test_browser_submit_requires_same_shop_and_positive_id(tmp_path, monkeypatch):
    from applications.doudian_publish.src import _browser_publish as web

    page = MagicMock()
    monkeypatch.setattr(web, "read_current_shop_name", lambda _: "测试店")
    page.locator.return_value.count.return_value = 0
    receipt = tmp_path / "receipt"
    with pytest.raises(ValueError, match="店铺"):
        web._submit_page(page, "测试店二店", receipt)
    assert not receipt.exists()
    page.expect_response.assert_not_called()
    response = page.expect_response.return_value.__enter__.return_value.value
    response.status = 200
    response.json.return_value = {"code": 0, "data": {"product_id": "456"}}
    assert web._submit_page(page, "测试店", receipt) == "456"
    assert receipt.read_text() == "browser-pending"


@pytest.mark.parametrize("reason", [
    "类目核验失败：必填属性「材质」缺少可提交的值",
    "类目核验失败：销售规格「颜色分类」未匹配标准值",
])
def test_preflight_error_survives_feishu_timeout(submitted_product, reason):
    # 失败回写只更新原记录，网络重试不能再次执行发布，更不能写入已上架商品库。
    product, loader = submitted_product
    workflow.publish_product.return_value = {"block": [reason]}
    loader.update_publish_status.side_effect = [auto.RequestException("模拟超时"), None]
    result = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert result["block"] == [reason]
    assert loader.update_publish_status.call_count == 2
    loader.update_publish_status.assert_called_with("recTest", status="数据异常", remark=reason)
    workflow.publish_product.assert_called_once()
    loader.client.update_record.assert_not_called()
    auto.write_one_published_to_db.assert_not_called()


@pytest.mark.parametrize("nested", [None, "recExisting"])
def test_prepared_task_keeps_record_id_for_preflight_writeback(monkeypatch, nested):
    from applications.doudian_publish.src import publish as doudian_publish

    publish = MagicMock(return_value={"block": ["类目核验失败"]})
    monkeypatch.setattr(doudian_publish, "ensure_run_log", MagicMock())
    monkeypatch.setattr(doudian_publish, "publish_from_task_params", publish)
    product = {"上架属性": {"品牌": "测试"}}
    if nested:
        product["记录id"] = nested
    result = doudian_publish.run({"prepared_upstream_task_id": "test", "record_id": "recTop",
                                  "task_param": product, "ensure_login": False, "do_submit": False})
    assert result["ok"] is False
    assert auto.record_id_of(publish.call_args.args[0]) == (nested or "recTop")
    assert product.get("记录id") == nested


def test_interrupted_review_recovers_same_product_locally(submitted_product, monkeypatch):
    product, loader = submitted_product

    def interrupt(*args):
        # 送审后跨设备可见的只有备注。可用于后续复查的商品 ID 单独保存在原设备。
        loader.client.update_record.assert_called_once()
        app, table, rid, fields = loader.client.update_record.call_args.args
        assert (app, table, rid) == ("test-app", "test-table", "recTest")
        assert set(fields) == {"备注"} and "待核验" in fields["备注"]
        assert "123" not in fields["备注"] and "http" not in fields["备注"]
        assert receipt.read_text(encoding="ascii") == "123"
        loader.get_product_record.return_value = {"fields": {"备注": [{"text": fields["备注"]}]}}
        loader.update_publish_status.assert_not_called()
        auto.write_one_published_to_db.assert_not_called()
        raise LeaseLost("测试任务中断")

    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    monkeypatch.setattr(auto, "verify_product_page", interrupt)
    with pytest.raises(LeaseLost):
        workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    # 模拟原设备拿到旧参数，必须复查同一商品，成功回填后才能清理本机回执。
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    monkeypatch.setattr(auto, "verify_product_page", verify_product_page)
    report = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["reconciled"] and report["商品ID"] == "123"
    workflow.publish_product.assert_called_once()
    workflow.prepare_product_assets.assert_called_once()
    assert loader.update_publish_status.call_args.kwargs["status"] == "已上架"
    assert not receipt.exists()
    auto.write_one_published_to_db.assert_called_once()


def test_missing_verification_cannot_publish_or_write_mysql(submitted_product, monkeypatch):
    # 防止异常分支只带着提交回执返回，绕过核验仍被任务、飞书或成功库认成已上架。
    product, loader = submitted_product
    monkeypatch.setattr(auto, "verify_product_page", MagicMock())
    report = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["block"] and not report["published_specs"]
    assert set(loader.client.update_record.call_args.args[-1]) == {"备注"}
    fields = loader.update_publish_status.call_args.kwargs
    assert set(fields) == {"status", "remark"} and fields["status"] == "数据异常"
    assert "123" not in fields["remark"]
    auto.write_one_published_to_db.assert_not_called()


def test_review_until_visible_only_then_writes_identity(submitted_product, monkeypatch):
    product, loader = submitted_product
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")

    def assert_pending():
        assert receipt.read_text(encoding="ascii") == "123"
        assert set(loader.client.update_record.call_args.args[-1]) == {"备注"}
        loader.update_publish_status.assert_not_called()
        auto.write_one_published_to_db.assert_not_called()

    def check_page(context, report):
        assert_pending()
        return "详情可见" if auto._pending_review.call_count == 2 else "商品已失效"

    auto._pending_review.side_effect = [True, True, False]
    monkeypatch.setattr(auto, "_buyer_detail_state", check_page)
    auto.time.sleep.side_effect = lambda seconds: assert_pending()
    report = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert not report["block"]
    loader.update_publish_status.assert_called_once()
    fields = loader.update_publish_status.call_args.kwargs
    assert fields["status"] == "已上架" and fields["product_id"] == "123"
    assert fields["product_link"] == auto.build_product_link("123") and fields["publish_time_ms"]
    assert not receipt.exists()
    auto.write_one_published_to_db.assert_called_once()


@pytest.mark.parametrize("existing", [True, False])
def test_review_timeout_never_sends_identity_to_bitable(submitted_product, existing):
    # 使用真实飞书字段构造器，直接核对发给多维表的字段，兼容旧版本已写入 ID 的复查任务。
    product, _ = submitted_product
    client = MagicMock()
    loader = auto.DoudianFeishuLoader(app_token="test-app", product_table="test-table", client=client)
    fields = {"商品ID": [{"text": "123"}]} if existing else {}
    client.get_record.return_value = {"record": {"fields": fields}}
    auto._pending_review.return_value = True
    result = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert result["block"] and bool(result.get("reconciled")) == existing
    assert workflow.publish_product.call_count == (0 if existing else 1)
    updates = [call.args[-1] for call in client.update_record.call_args_list]
    assert updates and "审核中" in updates[-1]["备注"]
    for update in updates:
        assert set(update) <= {"备注", "上架状态"}
        assert "123" not in update["备注"] and "http" not in update["备注"]
    auto.write_one_published_to_db.assert_not_called()


def test_verified_receipt_kept_until_final_feishu_update_succeeds(submitted_product, monkeypatch):
    product, loader = submitted_product
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    loader.update_publish_status.side_effect = auto.RequestException("模拟飞书回写中断")
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    report = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert any("回写已上架失败" in warning for warning in report["warn"])
    assert loader.update_publish_status.call_count == 3 and receipt.exists()
    loader.update_publish_status.side_effect = None
    report = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["reconciled"] and not receipt.exists()
    assert loader.update_publish_status.call_count == 4
    workflow.publish_product.assert_called_once()


def test_receipt_write_failure_blocks_and_recovers_locally(submitted_product, monkeypatch):
    product, loader = submitted_product
    loader.client.update_record.side_effect = FeishuApiError("模拟飞书不可用")
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    report = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["block"] and "123" not in report["block"][0]
    assert loader.client.update_record.call_count == 3
    auto._buyer_detail_state.assert_not_called()
    auto.write_one_published_to_db.assert_not_called()

    # 飞书恢复时原记录仍没有商品 ID。重新核验原商品，不能再次提交。
    loader.client.update_record.side_effect = None
    report = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert report["reconciled"] and report["商品ID"] == "123"
    workflow.publish_product.assert_called_once()
    assert all(set(call.args[-1]) == {"备注"} for call in loader.client.update_record.call_args_list)
    assert loader.update_publish_status.call_args.kwargs["product_id"] == "123"
    auto.write_one_published_to_db.assert_called_once()


@pytest.mark.parametrize("do_submit,update_feishu", [(False, True), (True, False)])
def test_receipt_respects_publish_flags(submitted_product, monkeypatch, do_submit, update_feishu):
    product, loader = submitted_product
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    workflow.publish_from_task_params(product, loader=loader, browser=MagicMock(),
                                  do_submit=do_submit, update_feishu=update_feishu)
    loader.client.update_record.assert_not_called()
    loader.update_publish_status.assert_not_called()


def test_force_republish_saves_new_product_instead_of_rechecking_old_one(submitted_product, monkeypatch):
    product, loader = submitted_product
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    report = workflow.publish_from_task_params(
        {**product, "商品ID": "100", "_force_republish": True}, loader=loader, browser=MagicMock(),
    )
    assert report["商品ID"] == "123" and not report.get("reconciled")
    assert set(loader.client.update_record.call_args.args[-1]) == {"备注"}
    assert loader.update_publish_status.call_args.kwargs["product_id"] == "123"
    workflow.publish_product.assert_called_once()


@pytest.mark.parametrize("outcome", ["直接通过", "审核后通过", "审核驳回", "查询异常", "原商品缺失"])
def test_dispatch_review_only_after_unconfirmed_submission(submitted_product, monkeypatch, outcome):
    # 通过真实注册入口执行上下游，浏览器、飞书和数据库均为离线替身。
    run_job = _mocked_business

    product, loader = submitted_product
    monkeypatch.setattr(auto, "DoudianFeishuLoader", MagicMock(return_value=loader))
    monkeypatch.setattr(auto, "DoudianPublishBrowser", MagicMock())
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    if outcome != "直接通过":
        auto._buyer_detail_state.return_value = "商品已失效"
    auto._pending_review.return_value = True
    if outcome == "查询异常":
        auto._pending_review.side_effect = TimeoutError()
    payload = {"task_params": product, "ensure_login": False, "_defer_doudian_review": True}
    result = run_job("doudian_publish", payload)
    assert result["ok"] and not auto.defer_review.get()
    auto.time.sleep.assert_not_called()
    if outcome == "直接通过":
        assert "pending_review" not in result
        auto._pending_review.assert_not_called()
        loader.client.update_record.assert_not_called()
        loader.update_publish_status.assert_called_once()
    else:
        pending = result["pending_review"]
        assert pending["product_id"] == "123" and pending["shop"] == "测试店"
        auto.write_one_published_to_db.assert_not_called()
        auto._buyer_detail_state.assert_called_once()
        loader.update_publish_status.assert_called_once_with("recTest", status="审核中", remark=auto.PENDING_NOTE)
        query = {"pending_review": pending, "ensure_login": False, "record_id": "recTest"}
        # 下游只读 Worker 保存的商家登录态，不能启动第二个浏览器。
        auto.DoudianPublishBrowser.reset_mock()
        merchant = auto.DoudianClient.return_value
        merchant.get.return_value.json.return_value = {"code": 0, "data": {"shop_name": "测试店"}}
        step = run_job("doudian_publish_check", query)
        assert step["review_retry"]["attempt"] == 2
        query["review_retry"] = step["review_retry"]
        if outcome != "查询异常":
            auto._pending_review.return_value = False
            shop_body = {"code": 0, "data": {"shop_name": "测试店"}}
            rejected = {"product_id": "123", "publish_status": 2, "audit_reason": "商品类目填写错误"}
            passed = {"product_id": "123", "publish_status": 1, "audit_time": 12345}
            merchant.get.return_value.json.side_effect = [
                shop_body, {"code": 0, "data": [rejected] if outcome == "审核驳回" else []},
                {"code": 0, "data": [passed]},
            ]
        if outcome == "原商品缺失":
            # 模拟旧任务已经空转多轮，本轮应直接结束并保留防重复提交的原回执。
            query["review_retry"]["missing"] = 61
            merchant.get.return_value.json.side_effect = [
                {"code": 1000004}, {"code": 0, "data": []}, {"code": 0, "data": []},
                {"code": 200, "st": 200, "errno": 0, "msg": "商品不存在或已彻底删除"},
            ]
            result = run_job("doudian_publish_check", query)
            assert not result["ok"] and "review_retry" not in result
            assert loader.update_publish_status.call_args.kwargs["status"] == "数据异常"
            assert auto.receipt_matches(auto.pending_receipt_path(loader, "recTest", "测试店"), "123")
            auto.write_one_published_to_db.assert_not_called()
            return
        auto._buyer_detail_state.reset_mock()
        result = run_job("doudian_publish_check", query)
        auto.DoudianPublishBrowser.assert_not_called()
        auto._buyer_detail_state.assert_not_called()
        if outcome == "查询异常":
            # 第三次超时仍保留原回执，恢复后用同一商品 ID 查通过记录。
            assert result["ok"] and result["review_retry"]["errors"] == 3
            assert result["report"]["商品核验"] == "审核中"
            loader.update_publish_status.assert_called_once()
            query["review_retry"] = result["review_retry"]
            auto._pending_review.side_effect = None
            auto._pending_review.return_value = False
            merchant.get.return_value.json.side_effect = [
                {"code": 0, "data": {"shop_name": "测试店"}},
                {"code": 0, "data": []},
                {"code": 0, "data": [{"product_id": "123", "publish_status": 1, "audit_time": 12345}]},
            ]
            result = run_job("doudian_publish_check", query)
        assert "review_retry" not in result
    workflow.publish_product.assert_called_once()
    auto.time.sleep.assert_not_called()
    fields = loader.update_publish_status.call_args.kwargs
    if outcome == "审核驳回":
        assert result["ok"] and fields["status"] == "审核驳回"
        assert set(fields) == {"status", "remark"}
        assert "商品类目填写错误" in fields["remark"] and "其他商品" not in fields["remark"]
        assert not auto.pending_receipt_path(loader, "recTest", "测试店").exists()
        auto.write_one_published_to_db.assert_not_called()
    else:
        assert result["ok"] and fields["status"] == "已上架"
        assert fields["product_id"] == "123" and fields["product_link"] == auto.build_product_link("123")
        auto.write_one_published_to_db.assert_called_once()
        assert not auto.pending_receipt_path(loader, "recTest", "测试店").exists()


@pytest.mark.parametrize("case", ["审核中", "店铺不符", "列表无记录", "审核时间为空", "商品不存在", "详情异常"])
def test_review_http_only(monkeypatch, case):
    # 复用真实分页逻辑，审核中命中立即结束，不能因为其他列表为空就发布成功。
    client = MagicMock()
    monkeypatch.setattr(auto, "DoudianClient", MagicMock(return_value=client))
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock())
    pid = "3860838646320071000"
    shop = "其他店" if case == "店铺不符" else "测试店"
    pending = {"product_id": pid, "publish_status": 0, "audit_time": 0, "audit_reason": None}
    client.get.return_value.json.side_effect = [
        {"code": 0, "data": {"shop_name": shop}},
        {"code": 0, "data": [pending] if case == "审核中" else []},
        {"code": 0, "data": []},
        {"code": 0, "data": [dict(pending, publish_status=1)] if case == "审核时间为空" else []},
        {"code": 200, "msg": "商品不存在或已彻底删除" if case == "商品不存在" else "服务异常"}
        if case in ("商品不存在", "详情异常") else {"code": 0, "data": {"product_id": pid}},
    ]
    report = {"商品ID": pid, "block": []}
    retry = auto.review_once(None, report, None, {"attempt": 65, "missing": 3}, review_shop="测试店")
    auto._buyer_detail_state.assert_not_called()
    if case == "商品不存在":
        client.get.assert_called_with("/product/tproduct/previewDetail", params={"product_id": pid})
        assert retry is None and report["商品核验"] == "核验失败"
        assert "商品不存在或已彻底删除" in report["block"][0]
        return
    assert retry and not report["block"] and report["商品核验"] == "审核中"
    if case == "详情异常":
        assert retry["errors"] == 1 and retry["missing"] == 0
    elif case == "店铺不符":
        assert retry["errors"] == 1 and client.get.call_count == 1
    elif case == "审核中":
        assert retry["seen_pending"] and report["商品核验"] == "审核中"
        assert client.get.call_count == 2
        assert client.get.call_args.args[0] == "/product/tproduct/publishList"
        assert client.get.call_args.kwargs["params"] == {"page": 0, "pageSize": 20, "publish_status": 0}
    else:
        assert retry["missing"] == 4 and not retry["errors"]


def test_review_network_failure_keeps_confirmed_pending_status(submitted_product):
    # 已经查到过审核中时，后续网络异常不能把飞书状态改成审核驳回或数据异常。
    auto._pending_review.side_effect = TimeoutError()
    report = {"商品ID": "123", "block": []}
    progress = {"attempt": 3, "seen_pending": True, "errors": 2}
    assert auto.review_once(MagicMock(), report, MagicMock(), progress) is None
    assert report["商品核验"] == "审核中" and report["block"]


def _old_receipt(loader, pid="100"):
    """复现旧网关重跑场景，任务和飞书都没有商品 ID，只有原设备留有回执。"""
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(pid, encoding="ascii")
    return receipt


def test_old_receipt_rejection_releases_only_after_successful_writeback(submitted_product, monkeypatch):
    product, loader = submitted_product
    receipt = _old_receipt(loader)
    browser = MagicMock()
    browser.page.evaluate.return_value = {"code": 0, "data": [
        {"product_id": "100", "publish_status": 2, "audit_reason": [{"reason": "请修改商品类目"}]},
    ]}
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="商品已失效"))
    loader.update_publish_status.side_effect = auto.RequestException("模拟飞书连接中断")
    first = workflow.publish_from_task_params(product, loader=loader, browser=browser)
    assert first["商品核验"] == "审核驳回" and receipt.read_text() == "100"
    assert first["warn"] and loader.update_publish_status.call_count == 3
    loader.update_publish_status.side_effect = None
    second = workflow.publish_from_task_params(product, loader=loader, browser=browser)
    assert second["reconciled"] and second["block"] == ["审核驳回，请修改商品类目"]
    loader.update_publish_status.assert_called_with("recTest", status="审核驳回", remark=second["block"][0])
    assert not receipt.exists()
    workflow.publish_product.assert_not_called()
    auto.write_one_published_to_db.assert_not_called()

    # 只有下一次用户重新执行才生成新商品，驳回当轮不会自动再发。
    auto._buyer_detail_state.return_value = "详情可见"
    result = workflow.publish_from_task_params(product, loader=loader, browser=browser)
    assert not result["block"] and result["商品ID"] == "123"
    workflow.publish_product.assert_called_once()


@pytest.mark.parametrize("reason", [None, "", [{}], [{"reason": ""}], [1], {"other": "未知"}])
def test_inconclusive_receipt_never_reposts(submitted_product, monkeypatch, reason):
    product, loader = submitted_product
    receipt = _old_receipt(loader)
    browser = MagicMock()
    browser.page.evaluate.return_value = {"code": 0, "data": [
        {"product_id": "999", "publish_status": 2, "audit_reason": "其他商品驳回"},
        {"product_id": "100", "publish_status": 2, "audit_reason": reason},
    ]}
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="商品已失效"))
    result = workflow.publish_from_task_params(product, loader=loader, browser=browser)
    assert result["商品核验"] == "核验失败" and result["block"]
    assert auto._pending_review.call_count == 3 and auto.time.sleep.call_count == 2
    assert receipt.read_text() == "100"
    workflow.publish_product.assert_not_called()
    auto.write_one_published_to_db.assert_not_called()


def test_old_review_cannot_clear_a_new_receipt(submitted_product):
    _, loader = submitted_product
    receipt = _old_receipt(loader, "200")
    report = {"商品核验": "审核驳回", "商品ID": "100", "block": ["审核驳回"], "_pending_receipt": receipt}
    writeback_feishu(report, loader=loader, record_id="recTest", do_submit=True,
                      update_feishu=True, log=MagicMock())
    assert receipt.read_text() == "200"
    loader.update_publish_status.assert_not_called()


def test_deferred_review_cannot_overwrite_an_already_closed_receipt(submitted_product, monkeypatch):
    run_job = _mocked_business

    product, loader = submitted_product
    monkeypatch.setattr(auto, "DoudianFeishuLoader", MagicMock(return_value=loader))
    monkeypatch.setattr(auto, "DoudianPublishBrowser", MagicMock())
    auto._pending_review.return_value = True
    result = run_job("doudian_publish", {"task_param": product, "ensure_login": False,
                                         "_defer_doudian_review": True})
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    receipt.unlink()
    with pytest.raises(auto.AutoPublishError, match="回执"):
        run_job("doudian_publish_check", {"pending_review": result["pending_review"], "ensure_login": False})
    auto._pending_review.assert_called_once()
    loader.update_publish_status.assert_called_once()


@pytest.mark.parametrize("defer", [True, False])
def test_manual_deleted_receipt_is_bound_to_one_old_product(submitted_product, monkeypatch, defer):
    run_job = _mocked_business

    product, loader = submitted_product
    receipt = _old_receipt(loader)
    loader.get_product_record.return_value = {"fields": {"上架状态": "数据异常", "商品ID": ""}}
    monkeypatch.setattr(auto, "DoudianFeishuLoader", MagicMock(return_value=loader))
    monkeypatch.setattr(auto, "DoudianPublishBrowser", MagicMock())
    monkeypatch.setattr(auto, "_rejection_reason", MagicMock(return_value=""))
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(side_effect=["商品已失效", "详情可见"]))
    payload = {"task_param": product, "prepared_upstream_task_id": "upstream",
               "confirm_deleted_product_id": "100", "ensure_login": False, "_defer_doudian_review": defer}
    result = run_job("doudian_publish", payload)
    assert result["ok"] and result["report"]["商品ID"] == "123"
    assert not receipt.exists() and "pending_review" not in result
    assert loader.update_publish_status.call_args.kwargs["product_id"] == "123"
    # 参数仍留在旧任务时，再点击立即执行也不能放行第二次。
    with pytest.raises(auto.AutoPublishError, match="回执"):
        run_job("doudian_publish", payload)
    workflow.publish_product.assert_called_once()
    auto.write_one_published_to_db.assert_called_once()


@pytest.mark.parametrize("state", ["审核中", "详情可见", "查询异常", "买家页超时", "回执不匹配", "飞书已有商品"])
def test_manual_confirmation_never_overrides_live_product(submitted_product, monkeypatch, state):
    run_job = _mocked_business

    product, loader = submitted_product
    receipt = _old_receipt(loader)
    loader.get_product_record.return_value = {"fields": {"上架状态": "数据异常"}}
    monkeypatch.setattr(auto, "DoudianFeishuLoader", MagicMock(return_value=loader))
    monkeypatch.setattr(auto, "DoudianPublishBrowser", MagicMock())
    monkeypatch.setattr(auto, "_rejection_reason", MagicMock(return_value=""))
    detail = {"买家页超时": "待核验", "详情可见": "详情可见"}.get(state, "商品已失效")
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value=detail))
    auto._pending_review.return_value = state == "审核中"
    if state == "查询异常":
        auto._pending_review.side_effect = TimeoutError()
    if state == "飞书已有商品":
        loader.get_product_record.return_value = {"fields": {"商品ID": [{"text": "999"}]}}
    with pytest.raises(auto.AutoPublishError):
        run_job("doudian_publish", {"task_params": product, "ensure_login": False,
                "confirm_deleted_product_id": "999" if state == "回执不匹配" else "100"})
    assert receipt.read_text() == "100"
    workflow.publish_product.assert_not_called()
    loader.update_publish_status.assert_not_called()


@pytest.mark.parametrize("key", ["task_param", "task_params"])
def test_business_payload_cannot_force_republish(submitted_product, monkeypatch, key):
    run_job = _mocked_business

    product, loader = submitted_product
    _old_receipt(loader)
    monkeypatch.setattr(auto, "DoudianFeishuLoader", MagicMock(return_value=loader))
    monkeypatch.setattr(auto, "DoudianPublishBrowser", MagicMock())
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    payload = {key: {**product, "_force_republish": True, "confirm_deleted_product_id": "100"},
               "ensure_login": False}
    result = run_job("doudian_publish", payload)
    assert result["ok"] and result["report"]["商品ID"] == "100"
    workflow.publish_product.assert_not_called()


@pytest.mark.parametrize("fields", [
    {"上架状态": "审核中"},
    {"上架状态": "数据异常", "备注": auto.PENDING_NOTE},
    {"上架状态": "数据异常", "备注": [{"text": auto.REVIEW_NOTE + "。审核中列表未找到该商品"}]},
])
def test_failed_snapshot_on_another_worker_cannot_publish_without_receipt(submitted_product, monkeypatch, fields):
    run_job = _mocked_business

    product, loader = submitted_product
    loader.get_product_record.return_value = {"fields": fields}
    monkeypatch.setattr(auto, "DoudianFeishuLoader", MagicMock(return_value=loader))
    monkeypatch.setattr(auto, "DoudianPublishBrowser", MagicMock())
    with pytest.raises(auto.AutoPublishError, match="原设备"):
        run_job("doudian_publish", {"task_param": {**product, "上架状态": "数据异常"}, "ensure_login": False})
    workflow.publish_product.assert_not_called()
    loader.update_publish_status.assert_not_called()


def test_failed_snapshot_with_rejection_can_publish_after_correction(submitted_product, monkeypatch):
    run_job = _mocked_business

    product, loader = submitted_product
    loader.get_product_record.return_value = {"fields": {"上架状态": "审核驳回", "备注": "请修改商品类目"}}
    monkeypatch.setattr(auto, "DoudianFeishuLoader", MagicMock(return_value=loader))
    monkeypatch.setattr(auto, "DoudianPublishBrowser", MagicMock())
    monkeypatch.setattr(auto, "_buyer_detail_state", MagicMock(return_value="详情可见"))
    result = run_job("doudian_publish", {"task_param": {**product, "上架状态": "数据异常"}, "ensure_login": False})
    assert result["ok"] and result["report"]["商品ID"] == "123"
    workflow.publish_product.assert_called_once()


@pytest.mark.parametrize("pending", [True, False])
def test_review_shop_parameter_error_rechecks_exact_id(monkeypatch, pending):
    # 店铺信息接口参数异常时，仍能按回执核对发布记录，超过 60 轮也能继续等审核。
    client = MagicMock()
    monkeypatch.setattr(auto, "DoudianClient", MagicMock(return_value=client))
    row = {"product_id": "123", "publish_status": 0}
    client.get.return_value.json.side_effect = [
        {"code": 1000004}, {"code": 0, "data": [row] if pending else []},
        {"code": 0, "data": []},
        {"code": 0, "data": [dict(row, publish_status=1, audit_time=123)]},
    ]
    report = {"商品ID": "123", "block": []}
    progress = {"attempt": 65, "errors": 2, "seen_pending": True}
    retry = auto.review_once(None, report, None, progress, review_shop="测试店")
    assert not report["block"]
    if pending:
        assert retry["attempt"] == 66 and retry["errors"] == 0
    else:
        assert retry is None and report["商品核验"] == "审核通过"


def test_review_rejected_without_reason():
    # 仅在有审核时间的驳回记录上允许缺省原因，避免把空占位记录误认成驳回。
    client = MagicMock()
    row = {"product_id": "123", "publish_status": 2, "audit_reason": None}
    client.get.return_value.json.return_value = {"code": 0, "data": [row]}
    assert not auto._rejection_reason(None, client, "123")
    row["audit_time"] = 123
    assert "未提供" in auto._rejection_reason(None, client, "123")


def test_manual_browser_mode_is_idempotent_and_shop_scoped(submitted_product, capsys):
    """手动降级只切换本机指定店铺的渠道，不触发上架或清除待核验商品。"""
    from doudian import cli  # 通过实际命令行入口检查持久化状态和查询输出。

    _, loader = submitted_product
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text("browser-pending", encoding="ascii")
    for action in ("downgrade", "downgrade", "status", "reset"):
        assert cli.main(["publish-mode", action, "--shop", "测试店"]) == 0
        expected = action != "reset"
        assert auto.browser_mode("测试店") == expected
        assert ("网页提交" if expected else "API 优先") in capsys.readouterr().out
        assert not auto.browser_mode("另一店")
        assert receipt.read_text() == "browser-pending"
    workflow.publish_product.assert_not_called()


def test_browser_mode_is_per_shop_and_reset_preserves_receipt(submitted_product, monkeypatch):
    """同店第二单跳过接口提交，解除降级不能删除未确认的商品。"""
    from applications.doudian_publish.src import _browser_publish as web

    product, loader = submitted_product
    monkeypatch.setattr(web, "_publish_page", MagicMock(side_effect=ValueError("页面未就绪")))
    workflow.publish_product.side_effect = lambda *a, **k: {
        "block": ["非官方途径"], "risk_blocked": True, "ok": [], "_web_form": {"title": "测试"},
    }
    for shop in ("测试店", "测试店", "另一店"):
        workflow.publish_from_task_params(product, loader=loader, browser=MagicMock(), shop=shop)
    assert [c.kwargs["browser_submit"] for c in workflow.publish_product.call_args_list] == [False, True, False]
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text("browser-pending", encoding="ascii")
    auto.set_browser_mode("测试店", False)
    assert not auto.browser_mode("测试店") and auto.browser_mode("另一店")
    assert receipt.read_text() == "browser-pending"


def test_stale_snapshot_checks_browser_reservation(submitted_product):
    """另一设备只拿到待上架快照时，也必须检查飞书上的网页占位。"""
    product, loader = submitted_product
    loader.get_product_record.return_value = {"fields": {"备注": auto.WEB_PENDING}}
    with pytest.raises(auto.AutoPublishError, match="原设备"):
        workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    workflow.publish_product.assert_not_called()
    loader.update_publish_status.assert_not_called()


def test_browser_reservation_is_before_click_and_blocks_other_workers(submitted_product, monkeypatch, tmp_path):
    """原设备丢失响应时，另一设备不能从旧快照重发。"""
    from applications.doudian_publish.src import _browser_publish as web

    product, loader = submitted_product
    db, page = MagicMock(), MagicMock()
    cursor = MagicMock()
    monkeypatch.setattr(auto, "MysqlClient", lambda: db)
    db.connection.return_value.__enter__.return_value = (None, cursor)
    cursor.fetchone.return_value = {"acquired": 1}
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    monkeypatch.setattr(web, "_guard", MagicMock())
    fields = loader.get_product_record.return_value["fields"]
    loader.update_publish_status.side_effect = lambda rid, **kw: fields.update(备注=kw["remark"])
    page.expect_response.return_value.__enter__.return_value.value.json.return_value = {"code": 0}
    def click(**options):
        if not options.get("trial"):
            assert fields["备注"] == auto.WEB_PENDING
            assert receipt.read_text() == "browser-pending"
    page.get_by_role.return_value.click.side_effect = click
    with pytest.raises(ValueError, match="未确认"):
        web._submit_page(page, "测试店", receipt, {
            "reserve": lambda: auto.reserve_browser(loader, "recTest", receipt)
        })
    other = tmp_path / "另一设备" / receipt.name
    with pytest.raises(ValueError, match="原设备"):
        web._submit_page(page, "测试店", other, {
            "reserve": lambda: auto.reserve_browser(loader, "recTest", other)
        })
    assert not other.exists() and receipt.exists()
    assert loader.update_publish_status.call_count == 1
    assert sum(not c.kwargs.get("trial") for c in page.get_by_role.return_value.click.call_args_list) == 1


@pytest.mark.parametrize("pid", ["456", None])
def test_recovery_does_not_reset_shop(submitted_product, monkeypatch, pid):
    from doudian import cli  # 走正式命令行解析，验证互斥的两种人工核对结果。

    product, loader = submitted_product
    db, cursor = MagicMock(), MagicMock()
    monkeypatch.setattr(auto, "MysqlClient", lambda: db)
    db.connection.return_value.__enter__.return_value = (None, cursor)
    cursor.fetchone.return_value = {"acquired": 1}
    monkeypatch.setattr(auto, "DoudianFeishuLoader", lambda: loader)
    auto.set_browser_mode("测试店", True)
    receipt = auto.pending_receipt_path(loader, "recTest", "测试店")
    receipt.parent.mkdir(parents=True)
    receipt.write_text("browser-pending", encoding="ascii")
    loader.get_product_record.return_value["fields"]["备注"] = auto.WEB_PENDING
    args = ["publish-receipt", "--shop", "测试店", "--record-id", "recTest"]
    decision = ["--product-id", pid] if pid else ["--confirm-not-created"]
    assert cli.main(args + decision) == 0
    if pid:
        assert receipt.read_text() == pid
        loader.update_publish_status.assert_not_called()
    else:
        assert not receipt.exists()
        loader.update_publish_status.assert_called_once()
    assert auto.browser_mode("测试店")
    assert cli.main(["publish-mode", "reset", "--shop", "测试店"]) == 0
    assert not auto.browser_mode("测试店")
    workflow.publish_product.assert_not_called()


def test_main_images_use_ordered_slots_and_require_new_preview():
    from applications.doudian_publish.src import _browser_publish as web

    page, root, previews, slots = MagicMock(), MagicMock(), MagicMock(), MagicMock()
    page.locator.return_value = root
    slots.count.return_value = 3
    previews.count.side_effect = [1, 2, 2, 3]
    def locate(selector):
        if selector == "主图槽位":
            return slots
        if "background-image" in selector:
            return previews
        locator = MagicMock()
        locator.count.return_value = 0
        return locator
    root.locator.side_effect = locate
    web._upload(page, "主图", "主图槽位", None, ["2.png", "3.png"], offset=1)
    assert slots.first.click.call_count == 2
    slots.nth.assert_not_called()
    chosen = page.expect_file_chooser.return_value.__enter__.return_value.value.set_files
    assert [c.args[0] for c in chosen.call_args_list] == ["2.png", "3.png"]
    previews.count.side_effect = [0, 0]
    with pytest.raises(ValueError, match="图片数量"):
        web._upload(page, "主图", "主图槽位", None, ["4.png"])

def test_browser_multi_group_uses_standard_measurement_and_shared_size(monkeypatch):
    """第一组按规格名回读价格，第二组仅共享均码，不引入额外库存行。"""
    from applications.doudian_publish.src import _browser_publish as web

    # 组定位由真实 DOM 用例验证，这里仅检查计量选项和价格行绑定。
    monkeypatch.setattr(web, "_sales_group", MagicMock())
    page, rows, option = MagicMock(), MagicMock(), MagicMock()
    rows.count.return_value = 1
    rows.filter.return_value.count.side_effect = [0, 0]
    row = rows.filter.return_value
    row.locator.return_value.input_value.side_effect = ["19.90", "10", "001"]
    def locate(selector):
        if "virtual-holder" in selector:
            # 本例模拟普通表格，不挂载虚拟滚动容器。
            holder = MagicMock()
            holder.filter.return_value.count.return_value = 0
            return holder
        if selector.startswith("tr."):
            return rows
        if "menu-item" in selector:
            return option
        return MagicMock()
    page.locator.side_effect = locate
    web._fill_skus(page, {
        "groups": [
            {"name": "套餐", "spec_values": [{"name": "2包", "measure_info": {"template_id": 1}}]},
            {"name": "尺码大小", "spec_values": [{"name": "均码"}]},
        ],
        "skus": [{"name": "2包", "price": 19.9, "stock": 10, "code": "001"}],
    })
    assert option.filter.return_value.click.call_count == 2
    assert [call.args[0] for call in row.locator.return_value.fill.call_args_list] == ["19.9", "10", "001"]


def test_disabled_downgrade_does_not_switch_after_refusal(submitted_product, monkeypatch):
    """关闭应用降级时即便接口拒绝，也只保留拒绝报告。"""
    from applications.doudian_publish.src import _browser_publish as web

    product, loader = submitted_product
    client = MagicMock()
    client._call.return_value = {"enabled": False, "items": [{"browser": False}]}
    monkeypatch.setattr(auto, "_mode_client", lambda: client)
    monkeypatch.setattr(web, "_publish_page", MagicMock())
    workflow.publish_product.return_value = {
        "block": ["非官方途径"], "risk_blocked": True, "ok": [], "_web_form": {"title": "测试"},
    }
    result = workflow.publish_from_task_params(product, loader=loader, browser=MagicMock())
    assert result["risk_blocked"] and not workflow.publish_product.call_args.kwargs["browser_submit"]
    web._publish_page.assert_not_called()
    assert client._call.call_count == 1
