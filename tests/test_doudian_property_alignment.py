"""验证抖店按当前类目定义提交商品属性，冲突时阻止提交。"""

from applications.doudian_publish.src.pipeline import _resolve_publish_properties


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


def test_customizable_select_keeps_standard_option_identity():
    """对齐披肩成功包。图案允许手填时，选中的标准条纹仍按平台选项提交。"""
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "1869", "label": "图案", "additions": {"ui_type": "select", "diy_type": 1},
         "options": [{"value_id": "34242", "value_name": "条纹"}]},
    ]}}}}
    values, errors = _resolve_publish_properties(schema, {"上架属性": {"图案": "条纹"}})
    assert not errors
    assert values["1869"] == [{"value_id": "34242", "value_name": "条纹", "diy_type": 0,
                               "measure_info": None, "tags": None}]
    values, errors = _resolve_publish_properties(schema, {"上架属性": {"图案": "手绘条纹"}})
    assert not errors
    assert values["1869"] == [{"value_id": "", "value_name": "手绘条纹", "diy_type": 1,
                               "measure_info": None, "tags": None}]


def test_pad_text_suggestions_are_not_standard_options():
    """两次护垫表单分别带无编号建议和空建议。普通文本都应能覆盖建议或沿用同名文本。"""
    text = {"ui_type": "text", "diy_type": 0}
    name = {"id": "1479", "label": "产品名称", "required": True, "additions": text}
    schema = {"data": {"model": {"category_properties": {"items": [
        name, {"id": "2685", "label": "生产企业名称", "required": True, "additions": text},
        {"id": "93", "label": "规格", "additions": text},
    ]}}}}
    for options in ([{"value_name": "卫生护垫"}], None):
        name["options"] = options
        for title in ("卫生护垫", "产妇护垫"):
            product = {"上架属性": {"产品名称": title, "生产企业名称": "示例企业", "规格": "20片"}}
            values, errors = _resolve_publish_properties(schema, product)
            assert not errors
            assert values == {
                "1479": [{"value_id": "0", "value_name": title}],
                "2685": [{"value_id": "0", "value_name": "示例企业"}],
                "93": [{"value_id": "0", "value_name": "20片"}],
            }
        # 旧任务中显式携带的非零 ID 仍需校验，不能因文本框允许手填就忽略错误。
        product["category_properties"] = {"1479": [{"value_id": "88", "value_name": "卫生护垫"}]}
        _, errors = _resolve_publish_properties(schema, product)
        assert any("value_id=88" in error for error in errors)


def test_pad_select_values_follow_current_schema_and_feishu():
    """飞书中的标准值和影刀手填值不同，不能根据成功包把所有护垫改成同一表层特点。"""
    schema = {"data": {"model": {"category_properties": {"items": [
        {"id": "2915", "label": "表层特点", "additions": {"ui_type": "select", "diy_type": 1},
         "options": [{"value_id": "29963", "value_name": "棉柔面"}]},
        {"id": "1880", "label": "产地", "additions": {"ui_type": "select", "diy_type": 0},
         "options": [{"value_id": "13850", "value_name": "中国大陆"}]},
        {"id": "2090", "label": "是否有香味", "additions": {"ui_type": "select", "diy_type": 0},
         "options": [{"value_id": "8448", "value_name": "无香气"}]},
    ]}}}}
    for surface, option_id, diy in (("棉柔面", "29963", 0), ("棉柔亲肤", "", 1)):
        values, errors = _resolve_publish_properties(schema, {"上架属性": {
            "表层特点": surface, "产地": "中国大陆", "是否有香味": "无香气",
        }})
        assert not errors
        assert values["2915"] == [{"value_id": option_id, "value_name": surface, "diy_type": diy,
                                   "measure_info": None, "tags": None}]
        assert values["1880"] == [{"value_id": "13850", "value_name": "中国大陆", "diy_type": 0,
                                   "measure_info": None, "tags": None}]
        assert values["2090"] == [{"value_id": "8448", "value_name": "无香气"}]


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
        ], "additions": {"ui_type": "select", "diy_type": 1}},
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


def _fabric_form(*others, **overrides):
    """推荐类目可以有自己的选项 ID，必须使用终选表单而非飞书原类目的 ID。"""
    fabric = {"id": "10", "label": "面料材质", "required": True,
              "options": [{"value_id": "71", "value_name": "聚乙烯"}], **overrides}
    return {"data": {"model": {"category_properties": {"items": [fabric, *others]}}}}


def test_material_fills_only_missing_required_fabric():
    for raw in ("聚乙烯", ["聚乙烯"], [{"text": "聚乙烯"}]):
        values, errors = _resolve_publish_properties(_fabric_form(), {"上架属性": {"材质": raw}})
        assert not errors
        assert values == {"10": [{"value_id": "71", "value_name": "聚乙烯"}]}
    form = _fabric_form(options=[], additions={"diy_type": 1})
    values, errors = _resolve_publish_properties(form, {"上架属性": {"材质": "聚乙烯"}})
    assert not errors
    assert values["10"] == [{"value_id": "0", "value_name": "聚乙烯", "diy_type": 1}]


def test_fabric_exact_name_or_explicit_id_takes_priority_over_material():
    for attrs in ({"材质": "棉", "面料材质": "聚乙烯"}, {"面料材质": "聚乙烯", "材质": "棉"}):
        values, errors = _resolve_publish_properties(_fabric_form(), {"上架属性": attrs})
        assert not errors and values["10"][0]["value_id"] == "71"
    rows = [{"value_id": "71", "value_name": "聚乙烯"}]
    values, errors = _resolve_publish_properties(_fabric_form(), {
        "上架属性": {"材质": "棉"}, "category_properties": {"10": rows},
    })
    assert not errors and values == {"10": rows}


def test_no_material_fallback_for_distinct_or_ambiguous_fields():
    for other in ("材质", "面料材质"):
        form = _fabric_form({"label": other, "id": "11"})
        values, errors = _resolve_publish_properties(form, {"上架属性": {"材质": "聚乙烯"}})
        assert errors and "10" not in values
    values, errors = _resolve_publish_properties(_fabric_form(), {
        "上架属性": {"包装材质": "聚乙烯", "面层材质": "聚乙烯"},
    })
    assert errors and not values
    assert _resolve_publish_properties(_fabric_form(required=False), {"上架属性": {"材质": "聚乙烯"}}) == ({}, [])


def test_material_alias_cannot_invent_options_or_percentages():
    for form in (_fabric_form(), _fabric_form(options=[])):
        values, errors = _resolve_publish_properties(form, {"上架属性": {"材质": "棉"}})
        assert not values and len(errors) == 1
        assert "面料材质" in errors[0] and "棉" in errors[0] and "选项" in errors[0]
    form = _fabric_form(options=[], additions={"ui_type": "measure", "diy_type": 1})
    values, errors = _resolve_publish_properties(form, {"上架属性": {"材质": "聚乙烯"}})
    assert not values and len(errors) == 1 and "占比" in errors[0]
    values, errors = _resolve_publish_properties(form, {"上架属性": {"材质": {"棉": 80, "麻": 20}}})
    assert not errors
    assert [row["value_name"] for row in values["10"]] == ["棉80%", "麻20%"]
    assert all("measure_info" in row for row in values["10"])


def test_final_category_measure_ids_survive_all_material_sources():
    # 商品切换类目后，模板、模块和单位编号均以目标类目为准，不能回退到默认面料模板。
    template = {"template_id": 42, "modules": [
        {"module_id": 10}, {"module_id": 11, "units": [{"unit_id": 30, "unit_name": "%"}]},
    ]}
    form = _fabric_form(options=[], additions={"measure_templates": [template]})
    for product in (
        {"上架属性": {"面料材质": {"棉": 100}}},
        {"上架属性": {"材质": "棉100%"}},
        {"category_properties": {"10": [{"value_name": "棉100%"}]}},
        {"category_properties": {"10": [{"measure_info": {"values": [
            {"value": "棉"}, {"value": "100", "unit_name": "%"},
        ]}}]}},
    ):
        values, errors = _resolve_publish_properties(form, product)
        assert not errors
        measure = values["10"][0]["measure_info"]
        assert measure["template_id"] == 42
        assert [part["module_id"] for part in measure["values"]] == [10, 11]
        assert measure["values"][1]["unit_id"] == 30
