"""验证抖店按当前类目定义提交商品属性，冲突时阻止提交。"""

from doudian.publish.pipeline import _resolve_publish_properties


def _schema():
    return {"data": {"model": {"category_properties": {"items": [
        {"id": "1", "label": "材质", "required": True, "options": [
            {"value_id": "10", "value_name": "PE"},
            {"value_id": "20", "value_name": "原生竹浆"},
        ]},
        {"id": "2", "label": "面层材质", "options": [{"value_id": "30", "value_name": "棉"}]},
        {"id": "3", "label": "型号", "additions": {"diy_type": 1}},
    ]}}}}


def test_source_attributes_match_exact_schema_labels_and_options():
    values, errors = _resolve_publish_properties(_schema(), {"上架属性": {
        "材质": [{"text": " 原生竹浆 "}], "面层材质": "棉", "型号": "T-100",
    }})
    assert errors == []
    assert values == {
        "1": [{"value_id": "20", "value_name": "原生竹浆"}],
        "2": [{"value_id": "30", "value_name": "棉"}],
        "3": [{"value_id": "0", "value_name": "T-100", "diy_type": 1}],
    }


def test_stale_preselected_option_cannot_replace_source_material():
    _, errors = _resolve_publish_properties(_schema(), {
        "上架属性": {"材质": "原生竹浆"},
        "category_properties": {"1": [{"value_id": "10", "value_name": "PE"}]},
    })
    assert any("预填值与上架属性不一致" in message for message in errors)


def test_unknown_option_uses_diy_like_yingdao_create():
    """枚举没有的值（含材质）按影刀新建属性：value_id=0 + diy_type。"""
    values, errors = _resolve_publish_properties(_schema(), {
        "上架属性": {
            "材质": "无纺布",
            "型号": "本色刀纸",
            "包装材质": "PE",
        },
    })
    assert values["1"] == [{"value_id": "0", "value_name": "无纺布", "diy_type": 1}]
    assert values["3"] == [{"value_id": "0", "value_name": "本色刀纸", "diy_type": 1}]
    # 本类目没有「包装材质」时跳过，不阻断（对齐影刀）。
    assert errors == []
    assert "包装材质" not in str(values)


def test_product_short_alias_skipped_when_category_has_no_product_name():
    """披肩等类目无「产品名称」时，「产品简称__」不进 category_properties。"""
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "1687", "label": "品牌", "required": True, "options": [
            {"value_id": "1713502881", "value_name": "哇爱"},
        ]},
    ]}}}}
    values, errors = _resolve_publish_properties(schema, {
        "上架属性": {
            "品牌": "哇爱",
            "产品简称__": "哇爱秋冬防风加厚孕妇披肩",
        },
    })
    assert errors == []
    assert values == {
        "1687": [{"value_id": "1713502881", "value_name": "哇爱"}],
    }


def test_product_short_alias_fills_product_name_when_present():
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "1479", "label": "产品名称", "additions": {"diy_type": 1}},
    ]}}}}
    values, errors = _resolve_publish_properties(schema, {
        "上架属性": {"产品简称__": "本色刀纸"},
    })
    assert errors == []
    assert values["1479"] == [
        {"value_id": "0", "value_name": "本色刀纸", "diy_type": 1}
    ]


def test_material_pe_diy_when_absent_from_textile_enum():
    """影刀成功包：材质 PE 不在枚举里，仍以 value_id=0 + diy 提交。"""
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "3127", "label": "材质", "required": True, "options": [
            {"value_id": "1", "value_name": "棉"},
            {"value_id": "2", "value_name": "桑蚕丝"},
        ], "additions": {"diy_type": 1}},
    ]}}}}
    values, errors = _resolve_publish_properties(schema, {
        "上架属性": {"材质": ["PE"]},
        "销售产品": "本色刀纸",
        "备注": "商品属性“材质：PE”与详情图中描述的材质“原生竹浆”不一致",
    })
    assert errors == []
    assert values["3127"] == [{"value_id": "0", "value_name": "PE", "diy_type": 1}]


def test_stale_prefill_id_still_blocks_when_name_mismatches_option():
    values, errors = _resolve_publish_properties(_schema(), {
        "上架属性": {"材质": "原生竹浆"},
        "category_properties": {"1": [{"value_id": "10", "value_name": "原生竹浆"}]},
    })
    assert any("选项 ID 与名称" in message for message in errors)
    assert values.get("1") == [{"value_id": "20", "value_name": "原生竹浆"}]


def test_explicit_name_beats_short_alias_and_empty_feishu_link():
    """飞书关联简称可能与展示名不同，空父记录不参与商品属性校验。"""
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "1479", "label": "产品名称", "required": True},
    ]}}}}
    for attrs in (
        {"产品简称__": [{"text": "储奶袋_感温"}], "产品名称": "感温储奶袋"},
        {"产品名称": "感温储奶袋", "产品简称": "内部简称"},
    ):
        attrs["父记录 4"] = [{"type": "text", "text_arr": []}]
        values, errors = _resolve_publish_properties(schema, {"上架属性": attrs})
        assert errors == []
        assert values["1479"][0]["value_name"] == "感温储奶袋"
