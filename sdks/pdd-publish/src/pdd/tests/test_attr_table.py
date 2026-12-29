# -*- coding: utf-8 -*-
"""表格型属性（control_type == 18）的 goods_properties 拼装（2026-12-15 加）。

背景
----
拼多多「材质成分」不是普通单选/多选，而是「选项 + 含量」的表格型属性：

- 模板 ``control_type == 18``，``table_rule_info_vo`` 描述数值列（0~100、1 位小数、单位 %），
  ``choose_max_num`` 是可选上限；
- 飞书存的值是成分映射 ``{"棉": "95", "其它": "5"}``；
- 前端保存时每个材质生成一条 goods_properties，含量写进 ``table_info_dto``。
"""

from __future__ import annotations

import pytest

from pdd.attr import AttrError, build_properties


def _template() -> dict:
    return {
        "modules": [
            {
                "id": 92041,
                "propertys": [
                    {
                        "id": 671445,
                        "name_alias": "材质成分",
                        "pid": 16,
                        "ref_pid": 3292,
                        "control_type": 18,
                        "choose_max_num": 7,
                        "value_unit": "",
                        "table_rule_info_vo": {
                            "table_value_min_value": "0",
                            "table_value_max_value": "100",
                            "table_value_precision": 1,
                            "table_value_unit": "%",
                        },
                        "values": {
                            "content": [
                                {"vid": 10571, "value": "棉"},
                                {"vid": 10629, "value": "其它"},
                            ]
                        },
                    }
                ],
            }
        ]
    }


def test_json_string_composition_builds_two_rows():
    raw = '{\n        "棉":"95",\n        "其它":"5"\n}'
    rows = build_properties(_template(), {"材质成分": raw})

    assert len(rows) == 2
    assert rows[0]["vid"] == 10571
    assert rows[0]["content"] == "棉"
    assert rows[0]["value"] == ""
    assert rows[0]["value_unit"] == ""
    assert rows[0]["table_info_dto"] == {"table_value_list": [{"value": "95", "unit": "%"}]}
    assert rows[1]["vid"] == 10629
    assert rows[1]["content"] == "其它"
    assert rows[1]["table_info_dto"] == {"table_value_list": [{"value": "5", "unit": "%"}]}


def test_dict_composition_builds_same_rows():
    rows = build_properties(_template(), {"材质成分": {"棉": "95", "其它": "5"}})

    assert len(rows) == 2
    assert [r["content"] for r in rows] == ["棉", "其它"]


def test_sum_not_100_raises():
    with pytest.raises(AttrError, match="总和需为 100%"):
        build_properties(_template(), {"材质成分": '{"棉":"95","其它":"6"}'})


def test_unknown_material_raises_with_options():
    with pytest.raises(AttrError, match="不在平台选项里"):
        build_properties(_template(), {"材质成分": '{"棉":"95","涤纶":"5"}'})


def test_more_than_choose_max_raises():
    tpl = _template()
    tpl["modules"][0]["propertys"][0]["choose_max_num"] = 1
    with pytest.raises(AttrError, match="最多可选 1 项"):
        build_properties(tpl, {"材质成分": '{"棉":"95","其它":"5"}'})


def test_non_numeric_amount_raises():
    with pytest.raises(AttrError, match="不是数字"):
        build_properties(_template(), {"材质成分": '{"棉":"95","其它":"五"}'})
