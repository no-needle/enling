"""面料等成分映射 → measure_info（通用，不绑死单个商品）。"""

# pytest 的参数化用例覆盖飞书文本、旧任务预填和异常成分表。
import pytest

from doudian.publish.measure_attr import (
    build_measure_property_values,
    format_measure_percent,
    parse_composition_map,
    percent_as_decimal,
)
from doudian.publish.pipeline import _resolve_publish_properties


def test_format_measure_percent_matches_yingdao():
    # 影刀成功包整数写 "20"；带小数才保留小数位。
    assert format_measure_percent("20") == "20"
    assert format_measure_percent("20%") == "20"
    assert format_measure_percent(50.5) == "50.5"
    assert percent_as_decimal("20") == "20.0"


def test_parse_composition_from_json_string_and_dict():
    raw = '{"聚酰胺纤维（锦纶/尼龙）":"20","粘胶纤维":"50","聚氨酯弹性纤维（氨纶）":"30"}'
    assert parse_composition_map(raw) == {
        "聚酰胺纤维（锦纶/尼龙）": "20",
        "粘胶纤维": "50",
        "聚氨酯弹性纤维（氨纶）": "30",
    }
    assert parse_composition_map(
        {"聚酰胺纤维（锦纶/尼龙）": 20, "粘胶纤维": "50"}
    ) == {"聚酰胺纤维（锦纶/尼龙）": "20", "粘胶纤维": "50"}


def test_build_measure_rows_match_yingdao_shape():
    rows = build_measure_property_values(
        {"聚酰胺纤维（锦纶/尼龙）": "20", "粘胶纤维": "50"}
    )
    assert len(rows) == 2
    first = rows[0]
    assert first["value_id"] == ""
    assert first["value_name"] == "聚酰胺纤维（锦纶/尼龙）20%"
    assert first["measure_info"]["template_id"] == 873
    values = first["measure_info"]["values"]
    assert values[0]["value"] == "聚酰胺纤维（锦纶/尼龙）"
    # 与 value_name 数字同串，不能是 "20.0"。
    assert values[1]["value"] == "20"
    assert values[1]["unit_name"] == "%"
    assert first["value_name"] == f"{values[0]['value']}{values[1]['value']}%"


def test_resolve_properties_uses_measure_info_not_diy_json():
    schema = {
        "data": {
            "model": {
                "category_properties": {
                    "items": [
                        {
                            "id": "785",
                            "label": "面料材质",
                            "required": True,
                            "additions": {"diy_type": 1, "ui_type": "measure"},
                        }
                    ]
                }
            }
        }
    }
    values, errors = _resolve_publish_properties(
        schema,
        {
            "上架属性": {
                "面料材质": {
                    "聚酰胺纤维（锦纶/尼龙）": "20",
                    "粘胶纤维": "50",
                    "聚氨酯弹性纤维（氨纶）": "30",
                }
            }
        },
    )
    assert errors == []
    rows = values["785"]
    assert len(rows) == 3
    assert all("measure_info" in row for row in rows)
    assert all(row.get("diy_type") is None for row in rows)
    assert rows[0]["measure_info"]["values"][1]["value"] == "20"
    assert rows[0]["value_name"] == "聚酰胺纤维（锦纶/尼龙）20%"
    assert '{"聚酰胺' not in str(rows)


def _material_schema():
    # 用不同于缺省值的模板编号，确保转换后的每一项都遵循最终类目下发的模板。
    field = {
        "id": "785", "label": "面料材质", "required": True,
        "additions": {"ui_type": "measure", "measure_template": {"template_id": 42}},
    }
    return {"data": {"model": {"category_properties": {"items": [field]}}}}


def test_newline_separated_composition_from_feishu():
    raw = '{"其它":"15"\n"无纺布":"25"\n"棉状木浆":"40"\n"高分子吸收体":"20"}'
    product = {"上架属性": {"面料材质": raw}}
    values, errors = _resolve_publish_properties(_material_schema(), product)
    assert not errors
    rows = values["785"]
    assert [row["value_name"] for row in rows] == ["其它15%", "无纺布25%", "棉状木浆40%", "高分子吸收体20%"]
    assert [row["measure_info"]["values"][1]["value"] for row in rows] == ["15", "25", "40", "20"]
    assert all(row["measure_info"]["template_id"] == 42 and "diy_type" not in row for row in rows)
    assert product["上架属性"]["面料材质"] == raw


def test_newline_composition_uses_same_rules_for_alias_and_explicit_values():
    raw = '{\r\n "棉": 55.5\r\n "麻": "44.50%"\r\n}'
    for product in (
        {"上架属性": {"面料材质": [{"text": raw}]}},
        {"上架属性": {"材质": raw}},
        {"category_properties": {"785": [{"value_name": raw}]}},
    ):
        values, errors = _resolve_publish_properties(_material_schema(), product)
        assert not errors
        assert [row["value_name"] for row in values["785"]] == ["棉55.5%", "麻44.5%"]


@pytest.mark.parametrize("raw", [
    '{"棉":"50"\n"麻":"未知"}',
    '{"棉":"50"\n"棉":"50"}',
    '{"棉": "101"}',
    '{"棉": "50"\n"麻": }',
    '{"棉": "50"\n"麻": "50"',
])
def test_malformed_composition_never_becomes_diy_text(raw):
    values, errors = _resolve_publish_properties(_material_schema(), {"上架属性": {"面料材质": raw}})
    assert "785" not in values
    assert errors and "面料材质" in errors[0] and "占比" in errors[0]
