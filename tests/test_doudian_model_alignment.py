"""抖店提交包 vs 影刀成功包的对齐校验。

背景（2026-12 本色刀纸 / 待产用品 1000005946）
--------------------------------------------
同一个商品：影刀 RPA 提交能正常过审，我们 API 版提交后「审核不通过 / 数据异常」。
逐字段比对后确认不是业务参数差异，而是**提交包结构没对齐**：

1. 影刀包带 8 个“表单默认值”字段（ai_spec_assistant / field_appeals /
   interest_free_activity / interest_free_open / published_warning_alerts /
   qualification / support_c_preview / reduce_type=2），我们早期完全没有；
2. 影刀**不发** market_price，我们旧实现必发；
3. 影刀的 schema.context 带全量 gray_components，我们为减体积丢了；
4. 影刀照抄发布页表单（含平台预填属性），我们只映射飞书「上架属性」。

本文件只测“包结构”，不碰真实接口。
"""

from applications.doudian_publish.src.pipeline import (
    YINGDAO_MODEL_KEYS,
    _check_model_vs_yingdao,
    _resolve_detail_prettify_uri,
)
from doudian.publish.product import (
    ProductPublisher,
    build_publish_model,
    extract_schema_context,
    schema_prefilled_properties,
)


def _flat_model(**kwargs):
    """拍平的最小 model，只看顶层键，不关心取值。"""
    base = dict(
        goods_category={"category_leaf_id": 1000005946},
        title="哇爱刀纸产妇专用",
        pic_urls=["https://example.invalid/pc.jpg"],
        price="19.9",
        stock=1000,
        freight_id="89488898",
    )
    base.update(kwargs)
    return build_publish_model(wrap_values=False, **base)


def test_envelope_fields_match_yingdao_defaults():
    model = _flat_model()
    # 影刀包有、我们早期缺的 8 个“表单默认值”
    assert model["ai_spec_assistant"] == {"task_results": None}
    assert model["field_appeals"] == {
        "freight_appeal": {"appealed": False},
        "title_appeal": {"appealed": False, "block_reason": ""},
    }
    assert model["interest_free_activity"] == []
    assert model["interest_free_open"] is False
    assert model["published_warning_alerts"] == {}
    assert model["qualification"] == {}
    assert model["support_c_preview"] is True
    # 影刀包 reduce_type = "2"（旧实现默认 "1"）
    assert model["reduce_type"] == "2"
    # 市场价默认不发
    assert "market_price" not in model
    # 需要时才发
    assert _flat_model(include_market_price=True)["market_price"] == "19.9"


def test_interest_free_activity_id_only_when_known():
    assert "interest_free_activity_id" not in _flat_model()
    model = _flat_model(interest_free_activity_id="IFA202508061521201431032346")
    assert model["interest_free_activity_id"] == {
        "activity_template_id": "IFA202508061521201431032346"
    }


def test_model_keys_cover_yingdao_baseline():
    """除了详情装修 token，其余顶层键都应覆盖影刀基线。"""
    model = _flat_model(
        main_image_three_to_four_urls=["https://example.invalid/m.jpg"],
        white_background_pic_urls=["https://example.invalid/w.jpg"],
        description_image_urls=["https://example.invalid/d.jpg"],
        category_properties={"3127": [{"value_id": "0", "value_name": "PE"}]},
        spec_detail=[],
        sku_detail=[],
        extra={
            "after_sale": {},
            "alli_promotion_plan_switch": False,
            "area_stock_switcher": False,
            "goods_category_appeal": False,
            "reference_price_enable": False,
            "title_prefix": "",
            "title_suffix": "",
            "title_use_brand_name": False,
        },
    )
    missing = [key for key in YINGDAO_MODEL_KEYS if key not in model]
    # 这三个依赖运行时数据：装修 token、免息模板、短标题，其余必须全覆盖。
    assert missing == [
        "detail_prettify_uri",
        "interest_free_activity_id",
        "short_product_name",
    ]


def test_model_diff_reports_missing_keys():
    report = {"ok": [], "warn": [], "block": []}
    _check_model_vs_yingdao({"title": {"value": "x"}}, report=report)
    assert report["model_diff"]["missing"]
    assert any("缺少 model 字段" in item for item in report["warn"])


def test_schema_context_keeps_gray_components_but_top_level_is_slim():
    ctx = {
        "token": "t",
        "n_token": "n",
        "shop_id": "128989560",
        "category_id": "1000005946",
        "gray_components": ["title", "detail_prettify_uri"],
    }
    full = extract_schema_context({"data": {"context": ctx}})
    assert full["gray_components"] == ["title", "detail_prettify_uri"]

    class _Client:
        def build_common_params(self):
            return {"appid": 1, "__token": "tok", "_bid": "ffa_goods", "_lid": "1"}

    payload = ProductPublisher(_Client())._build_schema_submit_payload(
        model={"title": {"value": "x"}},
        context=full,
        category_id="1000005946",
    )
    # schema.context 保留全量；顶层 context 精简掉 gray_components
    assert payload["schema"]["context"]["gray_components"]
    assert "gray_components" not in payload["context"]
    assert payload["context"]["token"] == "t"


def test_common_body_fields_appid_is_int():
    """body 里 ``appid`` 必须是 JSON 数字，和前端抓包一致。

    为什么单独钉这条
    ----------------
    ``client.build_common_params()`` 为拼 query 把 appid ``str()`` 成 ``"1"``；
    若直接塞进 body，就成了「字符串 1」。真机 getSchema / addWithSchema 抓包
    body 都是数字 ``1``（其余 ``__token`` / ``_bid`` / ``_lid`` 才是字符串）。
    这种差异不会报错，却会让后端走不同的校验分支。
    """

    class _StrClient:
        # 刻意返回字符串，还原真实 client 的行为（旧测试桩直接返回 int，掩盖了问题）
        def build_common_params(self):
            return {"appid": "1", "__token": "tok", "_bid": "ffa_goods", "_lid": "1"}

    body = ProductPublisher(_StrClient())._common_body_fields()
    assert body["appid"] == 1
    assert isinstance(body["appid"], int)
    assert body["__token"] == "tok"
    assert body["_bid"] == "ffa_goods"


def test_common_body_fields_appid_non_digit_untouched():
    """非纯数字的 appid 原样保留，避免把 '1.0' / 空值误转。"""

    class _OddClient:
        def build_common_params(self):
            return {"appid": None, "__token": "t", "_bid": "b", "_lid": "1"}

    assert ProductPublisher(_OddClient())._common_body_fields()["appid"] is None


def test_prefilled_properties_both_shapes():
    body = {
        "data": {
            "model": {
                "category_properties": {
                    "value": {"375": [{"value_id": "15790", "value_name": "手口专用"}]},
                    "items": [
                        {
                            "id": "2915",
                            "value": [{"value_id": "29963", "value_name": "棉柔亲肤"}],
                        },
                        {"id": "618", "value": []},
                    ],
                }
            }
        }
    }
    prefilled = schema_prefilled_properties(body)
    assert prefilled["375"][0]["value_name"] == "手口专用"
    assert prefilled["2915"][0]["value_id"] == "29963"
    assert "618" not in prefilled


def test_after_sale_respects_category_defaults():
    from applications.doudian_publish.src import pipeline

    # 锁定的已选保障要保留，当前类目不可用的保修期限不能沿用旧值。
    field = {"items": [{"id": "three_guarantees", "disabled": True, "required": True},
                       {"id": "fix_duration", "available": False}],
             "value": {"three_guarantees": {"selected": True, "option_id": "1"},
                       "fix_duration": {"selected": True, "option_id": "120"}}}
    sale = pipeline._publish_after_sale(field)
    assert "fix_duration" not in sale
    assert sale["three_guarantees"] == field["value"]["three_guarantees"]
    assert "three_guarantees" not in pipeline._publish_after_sale({})


def test_restricted_stock_mode_keeps_default():
    from applications.doudian_publish.src import pipeline

    for field in ({"disabled": True, "options": [{"value": "2"}]},
                  {"options": [{"value": "2", "disabled": True}]},
                  {"options": [{"value": "1"}]}):
        assert pipeline._publish_reduce_type(dict(field, value="1")) == "1"


def test_detail_prettify_uri_priority():
    assert _resolve_detail_prettify_uri(
        {"detail_prettify_uri": "detail_prettify_a_1"}, {"detail_prettify_uri": "x"}
    ) == "detail_prettify_a_1"
    assert _resolve_detail_prettify_uri(
        {}, {"detail_prettify_uri": "detail_prettify_b_2"}
    ) == "detail_prettify_b_2"
    assert _resolve_detail_prettify_uri({}, {}) is None
