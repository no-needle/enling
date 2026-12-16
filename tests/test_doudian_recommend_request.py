"""用模拟发布页验证抖店首图推荐和类目列表，不访问真实店铺。"""

# unittest.mock 模拟登录会话并检查实际传给请求层的参数。
from unittest.mock import Mock

from doudian.publish import pipeline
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
