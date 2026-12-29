"""用模拟发布页验证抖店首图推荐和类目列表，不访问真实店铺。"""

# unittest.mock 模拟登录会话并检查实际传给请求层的参数。
from unittest.mock import Mock

# pytest 验证平台不允许申诉时会停止提交。
import pytest

from applications.doudian_publish.src import pipeline
from doudian.publish.category import list_category_children


def test_category_options_filter():
    client = Mock()
    client.get.return_value.json.return_value = {"code": 0, "data": []}
    for cid in (0, 123):
        list_category_children(client, cid)
        client.get.assert_called_with(
            "/product/tproduct/categoryOptionsN", params={"cid": str(cid), "display_all": "0"}
        )


def test_manual_title_from_first_image(monkeypatch):
    pub = Mock()
    pub.client.build_common_params.return_value = {"appid": "1", "_lid": "query"}
    pub._common_body_fields.return_value = {"appid": 1, "_lid": "body"}
    post = Mock(return_value={"code": 0, "data": {"title": "建议标题"}})
    monkeypatch.setattr(pipeline, "signed_json_post", post)
    js = Mock()
    report = {}
    pipeline._soft_recommend_title(pub, "https://example.org/main.jpg", js, report)
    post.assert_called_once_with(
        js, "/product/tproduct/getRecommendTitle",
        {"img_url": "https://example.org/main.jpg", "action_type": "manual",
         "appid": 1, "_lid": "body"}, {"appid": "1", "_lid": "query"},
    )
    assert report["ai_title_recommend"]["code"] == 0
    post.side_effect = RuntimeError("url 含敏感参数")
    report = {}
    pipeline._soft_recommend_title(pub, "https://example.org/main.jpg", js, report)
    assert report["warn"] and "敏感参数" not in str(report)


def test_prediction_reports_deepest_valid_category():
    pub = Mock()
    for fourth, expected in (("456", "456"), ("0", "123")):
        pub.predict_category_n_until_done.return_value = {
            "code": 0, "data": {"candidate_category_details": [
                {"third_cid": "123", "fourth_cid": fourth}
            ]},
        }
        report = {}
        pipeline._soft_ai_recommend_category(
            pub, title="飞书标题", pic_urls=["https://example.org/main.jpg"], report=report
        )
        assert report["ai_category_predict"]["category_leaf_id"] == expected


def test_choose_open_recommendation(monkeypatch):
    first = dict(first_cid=1, second_cid=2, third_cid=3, status=0)
    second = dict(first, fourth_cid=4)
    data = {"candidate_category_details": [first, second], "support_category_appeal": True}
    original = {"category_leaf_id": 4}
    client = Mock()
    tree = Mock(side_effect=lambda _, parent: [
        {"id": n, "name": str(n), "enable": 1, "is_leaf": n == 4}
        for n in [int(parent) + 1]
    ])
    monkeypatch.setattr(pipeline, "list_category_children", tree)
    assert pipeline._choose_category(client, data, original) == original
    first["status"] = 2
    assert pipeline._choose_category(client, data, {"category_leaf_id": 9})["category_leaf_id"] == 4
    data["must_use_all_category"] = [first]
    data["select_category_limit"] = "not_support_manual_select"
    with pytest.raises(ValueError, match="资质"):
        pipeline._choose_category(client, data, original)
    with pytest.raises(ValueError):
        pipeline._choose_category(client, {}, original)
    # 即使平台支持申诉，唯一推荐项未开通时也不能再送审飞书原类目。
    with pytest.raises(ValueError, match="电动修甲刀"):
        pipeline._choose_category(client, {
            "candidate_category_details": [dict(first, category_full_name="电动修甲刀")],
            "support_category_appeal": True,
        }, original)
    tree.side_effect = None
    tree.return_value = []
    with pytest.raises(ValueError):
        pipeline._choose_category(client, {"candidate_category_details": [second]}, {})


def test_spec_rules_after_category_change():
    rules = {"all_spec_pic_required": True, "spec_single_limit": 1}
    schema = {"data": {"model": {"spec_detail": {"additions": rules}}}}
    with pytest.raises(ValueError, match="规格图"):
        pipeline._check_category_specs(schema, "规格", ["小"], {})
    with pytest.raises(ValueError, match="数量"):
        pipeline._check_category_specs(schema, "规格", ["小", "大"], {})
    pipeline._check_category_specs(schema, "规格", ["小"], {"小": "url"})


def test_schema_must_confirm_appeal():
    model = {"goods_category_appeal": {"value": True, "available": True, "disabled": False}}
    body = {"data": {"context": {"category_id": "22"}, "model": model}}
    pipeline._check_category_schema(body, 22, True)
    with pytest.raises(ValueError):
        pipeline._check_category_schema(body, 33, True)
    model["goods_category_appeal"]["value"] = False
    with pytest.raises(ValueError):
        pipeline._check_category_schema(body, 22, True)


def test_browser_poll_and_appeal_payload(monkeypatch):
    # 模拟页面先返回临时候选再完成预测，不能拿临时结果判断是否需要申诉。
    from doudian.publish import sign

    pub = pipeline.ProductPublisher(Mock())
    pub.client.build_common_params.return_value = {"appid": "1"}
    pub.publish_id = "test-publish"
    post = Mock(side_effect=[
        {"code": 0, "data": {"async_task_status": "running", "async_task_id": "test",
                             "candidate_category_details": [{"third_cid": 22}], "interval": 1}},
        {"code": 0, "data": {"async_task_status": "success",
                             "candidate_category_details": [{"third_cid": 11}]}},
    ])
    monkeypatch.setattr(pipeline, "signed_json_post", post)
    js = Mock()
    result = pipeline._soft_ai_recommend_category(
        pub, title="测试商品", pic_urls=["https://example.org/main.jpg"], report={}, execute_js=js
    )
    assert result["candidate_category_details"][0]["third_cid"] == 11
    assert post.call_args.args[2]["async_task_id"] == "test"
    assert post.call_args.args[2]["publish_id"] == "test-publish"
    schema = Mock(return_value={"code": 0})
    monkeypatch.setattr(sign, "signed_json_post", schema)
    for appeal in (True, False):
        sign.get_schema_via_browser(pub, js, category_leaf_id=22, title="测试商品",
                                    pic_urls=["https://example.org/main.jpg"], category_appeal=appeal)
        payload = schema.call_args.args[2]
        assert payload["model"]["goods_category_appeal"] == {"value": appeal}
        assert payload["context"]["feature"]["is_publish_by_pic"] == str(appeal).lower()


def test_appeal_only_after_recommendations_unavailable():
    prediction = {"candidate_category_details": [{"third_cid": 11, "status": 2}],
                  "support_category_appeal": True, "is_hit_category_appeal_num_limit": False}
    original = {"category_leaf_id": 22, "third_cname": "其他婴童洗护用品"}
    assert pipeline._select_publish_category(Mock(), prediction, original) == (original, True)
    for invalid in ({}, {"category_leaf_id": 11}):
        with pytest.raises(ValueError):
            pipeline._select_publish_category(Mock(), prediction, invalid)
    prediction["is_hit_category_appeal_num_limit"] = True
    with pytest.raises(ValueError, match="次数"):
        pipeline._select_publish_category(Mock(), prediction, original)
    prediction["candidate_category_details"].append({"third_cid": 22, "status": 0})
    assert pipeline._select_publish_category(Mock(), prediction, original) == (original, False)


def test_other_usable_category_cannot_replace_feishu_without_appeal():
    original = {"category_leaf_id": 22}
    prediction = {"candidate_category_details": [{"third_cid": 11, "status": 0}],
                  "support_category_appeal": True, "is_hit_category_appeal_num_limit": False}
    assert pipeline._select_publish_category(Mock(), prediction, original) == (original, True)
    prediction["support_category_appeal"] = False
    with pytest.raises(ValueError, match="未开放"):
        pipeline._select_publish_category(Mock(), prediction, original)
    prediction["candidate_category_details"].append({"third_cid": 22})
    assert pipeline._select_publish_category(Mock(), prediction, original) == (original, False)


def test_browser_switch_preserves_old_values_and_uses_target_context(monkeypatch):
    # 类目切换必须携带旧页面的值，包括空数组和 false，但不能把 items 规则传成用户输入。
    pub = Mock()
    pub._common_body_fields.return_value = {"appid": 1}
    pub.client.build_common_params.return_value = {"appid": "1"}
    source = {"data": {"context": {"category_id": "11", "feature": {"session_publish_id": "test"}},
                       "model": {"goods_category": {"value": {"category_leaf_id": 11}},
                                 "sku_detail": {"value": []}, "area_stock_switcher": {"value": False},
                                 "spec_detail": {"value": [{"name": "颜色分类"}], "items": [{"id": "test"}]},
                                 "goods_category_appeal": {"value": False}}}}
    post = Mock(return_value={"data": {"context": {"category_id": "22"}}})
    monkeypatch.setattr(pipeline, "signed_json_post", post)
    pipeline._switch_category_schema(pub, Mock(), source, 22, "测试", ["https://example.invalid/a.jpg"])
    _, path, body, _ = post.call_args.args
    assert path.endswith("/getSchema")
    assert body["context"]["operation_type"] == "select_normal,category_switch"
    assert body["context"]["category_id"] == "22"
    assert body["context"]["feature"]["session_publish_id"] == "test"
    assert body["model"]["goods_category"]["value"]["category_leaf_id"] == 11
    assert body["model"]["goods_category_appeal"] == {"value": True}
    assert body["model"]["spec_detail"] == {"value": [{"name": "颜色分类"}]}
    assert body["model"]["sku_detail"] == {"value": []}
    assert body["model"]["area_stock_switcher"] == {"value": False}
    assert source["data"]["context"] == {"category_id": "11", "feature": {"session_publish_id": "test"}}
    assert source["data"]["model"]["goods_category_appeal"]["value"] is False


def test_appeal_properties(monkeypatch):
    brand = {"value_name": "测试品牌", "value_id": "17"}
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "1687", "label": "品牌", "options": [brand], "required": True},
        {"id": "1479", "label": "产品名称", "required": True},
    ]}}}}
    pub = Mock()
    pub._common_body_fields.return_value = {}
    pub.client.build_common_params.return_value = {}
    post = Mock(return_value={"data": {"should_reject": False}})
    monkeypatch.setattr(pipeline, "signed_json_post", post)
    product = {"品牌": "测试品牌", "销售产品": "电动磨甲器"}
    props = pipeline._appeal_properties(pub, Mock(), schema, product, "22")
    assert props["1687"] == [brand]
    _, path, payload, params = post.call_args.args
    assert path.endswith("/getBadWordHint") and params["_field"] == "category_properties.1479"
    assert payload["category_leaf_id"] == 22 and payload["property_id"] == 1479
    assert payload["category_properties"]["1479"] == [{"value_name": "电动磨甲器", "value_id": "0"}]
    assert payload["category_properties"]["1687"] == [brand]
    post.return_value = {"data": {"should_reject": True, "reject_reason": "名称有误"}}
    with pytest.raises(ValueError, match="名称有误"):
        pipeline._appeal_properties(pub, Mock(), schema, product, 22)
