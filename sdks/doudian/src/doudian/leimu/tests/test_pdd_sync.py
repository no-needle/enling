"""拼多多属性模板映射与命名规则的离线单测。"""

import pytest

from doudian.leimu.feishu_sync import extract_missing_targets
from doudian.leimu.pdd_sync import (
    PDD_CATEGORY_TABLE_ID,
    PDD_CHANNEL_TABLE_ID,
    PDD_PRODUCT_TABLE_ID,
    PddSyncError,
    build_pdd_attribute_fields,
    build_pdd_table_name,
    build_pdd_table_plan,
    pdd_property_rows,
    validate_pdd_template,
)


def _template() -> dict:
    return {
        "id": 8888,
        "cat_ids": [100],
        "modules": [
            {
                "id": 55,
                "propertys": [
                    {
                        "id": 1001,
                        "name_alias": "品牌",
                        "required": True,
                        "control_type": 1,
                        "value_type": 0,
                        "choose_max_num": 1,
                        "values": {"content": [{"vid": 1, "value": "哇爱"}]},
                    },
                    {
                        "id": 1002,
                        "name_alias": "适用场景",
                        "required": False,
                        "control_type": 2,
                        "value_type": 0,
                        "choose_max_num": 3,
                        "values": {
                            "content": [
                                {"vid": 2, "value": "室内"},
                                {"vid": 3, "value": "户外"},
                                {"vid": 4, "value": "室内"},
                            ]
                        },
                    },
                    {
                        "id": 1003,
                        "name_alias": "容量",
                        "required": False,
                        "control_type": 0,
                        "value_type": 1,
                        "value_precision": 0,
                        "value_unit": "mL",
                    },
                    {
                        "id": 1004,
                        "name_alias": "长度",
                        "required": False,
                        "control_type": 0,
                        "value_type": 0,
                        "value_unit": "mm",
                    },
                    {
                        "id": 1005,
                        "name_alias": "材质成分",
                        "required": False,
                        "control_type": 18,
                        "value_type": 0,
                    },
                    {
                        "id": 1006,
                        "name_alias": "发证日期",
                        "required": False,
                        "control_type": 5,
                        "value_type": 5,
                    },
                ],
            }
        ],
    }


def test_pdd_attribute_field_mapping_and_option_dedupe():
    fields = build_pdd_attribute_fields(_template())
    by_name = {field["field_name"]: field for field in fields}
    assert by_name["*品牌"]["type"] == 3
    assert [item["name"] for item in by_name["*品牌"]["property"]["options"]] == ["哇爱"]
    assert by_name["适用场景"]["type"] == 4
    assert [item["name"] for item in by_name["适用场景"]["property"]["options"]] == ["室内", "户外"]
    assert by_name["容量"]["type"] == 2
    assert by_name["容量"]["property"]["formatter"] == "0"
    # 长度、成分表、日期沿用文本保存，避免日期时间戳影响下游按 JSON/文本取值。
    assert by_name["长度"]["type"] == 1
    assert by_name["材质成分"]["type"] == 1
    assert by_name["发证日期"]["type"] == 1


def test_pdd_number_formatter_caps_platform_precision():
    template = _template()
    template["modules"][0]["propertys"][2]["value_precision"] = 128
    fields = build_pdd_attribute_fields(template)
    capacity = next(field for field in fields if field["field_name"] == "容量")
    formatter = capacity["property"]["formatter"]
    assert capacity["type"] == 2
    # 255 是平台无限精度哨兵；沿用现有拼多多模板表的整数显示格式。
    assert formatter == "0"


def test_pdd_property_rows_keep_platform_metadata():
    rows, raw = pdd_property_rows(_template())
    assert len(rows) == 6 and len(raw) == 6
    capacity = next(row for row in rows if row["属性名称"] == "容量")
    assert capacity["控制类型"] == "0"
    assert capacity["值类型"] == "1"
    assert capacity["单位"] == "mL"
    assert '"id":1003' in capacity["完整定义（JSON）"]
    tags = next(row for row in rows if row["属性名称"] == "适用场景")
    assert tags["可选值（名称）"] == "室内；户外"


def test_pdd_template_validation_rejects_wrong_category_and_empty_modules():
    assert validate_pdd_template(_template(), 100)["id"] == 8888
    with pytest.raises(PddSyncError, match="不一致"):
        validate_pdd_template(_template(), 999)
    broken = _template()
    broken["modules"] = []
    with pytest.raises(PddSyncError, match="modules"):
        validate_pdd_template(broken, 100)


def test_pdd_table_name_removes_slashes_and_trims_spaces():
    resolved = {"path": "婴童用品>牙胶/牙刷/牙膏>乳牙刷/训练牙刷/护齿牙刷"}
    name = build_pdd_table_name(
        " 乳牙刷/训练牙刷/护齿牙刷 ",
        ("婴童用品", "牙胶/牙刷/牙膏", "乳牙刷/训练牙刷/护齿牙刷"),
        resolved,
    )
    assert name == "乳牙刷训练牙刷护齿牙刷_拼多多"
    # 源“渠道类目”明显写成其它层级时使用解析后的平台叶子名。
    assert build_pdd_table_name(
        "个人护理",
        ("婴童用品", "牙胶/牙刷/牙膏", "牙胶"),
        {"path": "婴童用品>牙胶/牙刷/牙膏>牙胶"},
    ) == "牙胶_拼多多"


def test_pdd_plan_uses_pdd_link_tables_and_formula_placeholder():
    plan = build_pdd_table_plan("牙胶_拼多多", _template())
    names = [field["field_name"] for field in plan["initial_fields"]]
    assert names[0] == "属性模版名称" and plan["initial_fields"][0]["type"] == 20
    by_name = {field["field_name"]: field for field in plan["base_fields"]}
    assert by_name["产品简称__"]["property"]["table_id"] == PDD_PRODUCT_TABLE_ID
    assert by_name["销售渠道"]["property"]["table_id"] == PDD_CHANNEL_TABLE_ID
    assert by_name["渠道类目"]["property"]["table_id"] == PDD_CATEGORY_TABLE_ID
    assert by_name["自动编号"]["type"] == 1005
    assert len(plan["attribute_fields"]) == 6


def test_extract_missing_targets_supports_pdd_channel():
    records = [
        {
            "record_id": "rec_pdd",
            "fields": {
                "销售渠道": [{"text": "拼多多", "type": "text"}],
                "属性模版表": None,
                "渠道类目编号": "00129",
                "渠道类目": "牙胶",
                "一级类目": "婴童用品",
                "二级类目": "牙胶/牙刷/牙膏",
                "三级类目": "牙胶",
            },
        },
        {
            "record_id": "rec_linked",
            "fields": {
                "销售渠道": "拼多多",
                "属性模版表": {"link": "https://example.test/tbl", "text": "牙胶_拼多多"},
                "一级类目": "婴童用品",
            },
        },
    ]
    targets = extract_missing_targets(records, channel="拼多多")
    assert len(targets) == 1
    assert targets[0].code == "00129"
    assert targets[0].levels[-1] == "牙胶"
