"""面料等成分映射 → measure_info（通用，不绑死单个商品）。"""

from doudian.publish.measure_attr import (
    build_measure_property_values,
    parse_composition_map,
    percent_as_decimal,
)
from doudian.publish.pipeline import _resolve_publish_properties


def test_percent_as_decimal_forces_one_place():
    assert percent_as_decimal("20") == "20.0"
    assert percent_as_decimal("20%") == "20.0"
    assert percent_as_decimal(50.5) == "50.5"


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
    assert values[1]["value"] == "20.0"
    assert values[1]["unit_name"] == "%"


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
    assert rows[0]["measure_info"]["values"][1]["value"] == "20.0"
    assert '{"聚酰胺' not in str(rows)
