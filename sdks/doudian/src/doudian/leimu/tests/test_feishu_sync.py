"""飞书渠道类目属性同步计划的离线单测。"""

# copy：模拟飞书字段对象时避免共用可变对象。
import copy

# re：模拟飞书保存公式后压缩空白的行为。
import re

from doudian.leimu.feishu_sync import (
    SourceCategory,
    build_attribute_fields,
    build_formula_expression,
    build_table_name,
    build_table_plan,
    ensure_template_table,
    extract_missing_targets,
)


def _schema_body() -> dict:
    return {
        "data": {
            "model": {
                "category_properties": {
                    "items": [
                        {
                            "id": "1",
                            "label": "材质",
                            "required": True,
                            "options": [
                                {"value_id": "1", "value_name": "棉"},
                                {"value_id": "2", "value_name": "涤纶"},
                                {"value_id": "3", "value_name": "棉"},
                            ],
                            "additions": {"ui_type": "select"},
                        },
                        {
                            "id": "2",
                            "label": "标签",
                            "required": False,
                            "options": [{"value_id": "4", "value_name": "A"}],
                            "additions": {"ui_type": "multi_select"},
                        },
                        {
                            "id": "3",
                            "label": "面料成分",
                            "required": True,
                            "additions": {
                                "ui_type": "multi_value_measure",
                                "measure_templates": [
                                    {
                                        "template_id": 873,
                                        "display_name": "面料成分",
                                        "value_modules": [
                                            {
                                                "module_id": 1854,
                                                "input_type": "enum_diy",
                                                "value_options": [{"label": "棉", "value": "棉"}],
                                            }
                                        ],
                                    }
                                ],
                            },
                        },
                        {
                            "id": "4",
                            "label": "货号",
                            "required": False,
                            "additions": {"ui_type": "text"},
                        },
                    ]
                }
            }
        }
    }


def test_extract_missing_targets_filters_douyin_empty_link():
    records = [
        {
            "record_id": "rec_douyin",
            "fields": {
                "销售渠道": [{"text": "抖音", "type": "text"}],
                "属性模版表": None,
                "渠道类目编号": "00044",
                "渠道类目": "固齿器",
                "一级类目": "母婴用品",
                "二级类目": "婴童洗护",
                "三级类目": "固齿器",
            },
        },
        {
            "record_id": "rec_tmall",
            "fields": {
                "销售渠道": "天猫",
                "属性模版表": None,
                "一级类目": "服装",
                "二级类目": "女装",
                "三级类目": "连衣裙",
            },
        },
        {
            "record_id": "rec_has_link",
            "fields": {
                "销售渠道": "抖音",
                "属性模版表": {"link": "https://example.test/tbl", "text": "已有_抖音"},
                "一级类目": "服装",
            },
        },
    ]
    targets = extract_missing_targets(records)
    assert len(targets) == 1
    assert targets[0].record_id == "rec_douyin"
    assert targets[0].levels == ("母婴用品", "婴童洗护", "固齿器")
    assert targets[0].channel_category == "固齿器"


def test_build_table_name_matches_existing_style_and_fixes_bad_source_name():
    normal = build_table_name(
        " 婴儿步前鞋/袜鞋 ",
        ("鞋靴", "童鞋", "婴儿步前鞋/袜鞋"),
        {"path": [{"name": "婴儿步前鞋/袜鞋"}]},
    )
    assert normal == "婴儿步前鞋_袜鞋_抖音"
    assert build_table_name(
        "安睡裤/安心裤",
        ("个人护理", "私处洗护", "安睡裤/安心裤"),
        {"path": [{"name": "安睡裤/安心裤"}]},
    ) == "安睡裤_安心裤_抖音"
    # 源表 00272 的“渠道类目”字段写成了“个人护理”，按三级叶子“护垫”命名。
    assert build_table_name(
        "个人护理",
        ("个人护理", "私处洗护", "护垫"),
        {"path": [{"name": "护垫"}]},
    ) == "护垫_抖音"


def test_attribute_fields_follow_existing_type_and_required_prefix_rules():
    fields = build_attribute_fields(_schema_body())
    by_name = {field["field_name"]: field for field in fields}
    assert set(by_name) == {"*材质", "标签", "*面料成分", "货号"}
    assert by_name["*材质"]["type"] == 3
    assert [o["name"] for o in by_name["*材质"]["property"]["options"]] == ["棉", "涤纶"]
    assert by_name["标签"]["type"] == 4
    # 度量属性沿用现有表的文本字段，值可填 JSON，不把 250 个面料选项创建成多选。
    assert by_name["*面料成分"]["type"] == 1
    assert by_name["货号"]["type"] == 1


def test_formula_uses_existing_field_order():
    expression = build_formula_expression(
        "tblNEW",
        {"产品简称__": "fldP", "销售渠道": "fldC", "渠道类目": "fldG", "自动编号": "fldN"},
    )
    assert "bitable::$table[tblNEW].$field[fldP]" in expression
    assert '& "_" &' in expression
    assert 'OR(' in expression and 'ISBLANK(' in expression
    assert '""' in expression


class _FakeAdmin:
    """只模拟 ensure_template_table 用到的建表/字段操作。"""

    def __init__(self) -> None:
        self.tables: dict[str, dict] = {}
        self.fields: dict[str, list[dict]] = {}
        self._counter = 0

    def _new_field(self, payload: dict) -> dict:
        self._counter += 1
        field = copy.deepcopy(payload)
        field["field_id"] = f"fld{self._counter:03d}"
        field.setdefault("property", {})
        return field

    def create_table(self, app_token: str, payload: dict) -> dict:
        self._counter += 1
        table_id = f"tbl{self._counter:03d}"
        self.tables[table_id] = {"table_id": table_id, "name": payload["name"]}
        self.fields[table_id] = [self._new_field(field) for field in payload["fields"]]
        return {"table_id": table_id}

    def list_fields(self, app_token: str, table_id: str) -> list[dict]:
        return copy.deepcopy(self.fields[table_id])

    def create_field(self, app_token: str, table_id: str, payload: dict) -> dict:
        field = self._new_field(payload)
        self.fields[table_id].append(field)
        return {"field": copy.deepcopy(field)}

    def update_field(self, app_token: str, table_id: str, field_id: str, payload: dict) -> dict:
        for index, field in enumerate(self.fields[table_id]):
            if field.get("field_id") == field_id:
                updated = copy.deepcopy(payload)
                updated["field_id"] = field_id
                # 真实飞书会保存为无换行的紧凑公式，回归测试同样模拟该行为。
                prop = updated.get("property")
                if updated.get("type") == 20 and isinstance(prop, dict):
                    if "formula_expression" in prop:
                        prop["formula_expression"] = re.sub(
                            r"\s+", "", str(prop["formula_expression"])
                        )
                self.fields[table_id][index] = updated
                return {"field": copy.deepcopy(updated)}
        raise AssertionError(f"field not found: {field_id}")


def test_ensure_template_table_creates_fields_formula_and_reuses_table():
    admin = _FakeAdmin()
    existing_tables: dict[str, dict] = {}
    plan = build_table_plan("材质_抖音", _schema_body())
    first = ensure_template_table(admin, plan=plan, existing_tables=existing_tables)
    assert first["action"] == "created"
    table_id = first["table_id"]
    assert existing_tables["材质_抖音"]["table_id"] == table_id
    fields = admin.list_fields("app", table_id)
    by_name = {field["field_name"]: field for field in fields}
    assert "属性模版名称" in by_name
    assert by_name["属性模版名称"]["type"] == 20
    formula = by_name["属性模版名称"]["property"]["formula_expression"]
    assert f"bitable::$table[{table_id}].$field[{by_name['产品简称__']['field_id']}]" in formula
    assert by_name["产品简称__"]["property"]["table_id"] == "tblMVdKl1xPLaXDT"
    assert by_name["自动编号"]["type"] == 1005
    assert first["field_count"] == len(fields)

    second = ensure_template_table(admin, plan=plan, existing_tables=existing_tables)
    assert second["action"] == "reused"
    assert second["table_id"] == table_id
    assert len(admin.tables) == 1
    assert second["fields_added"] == []
