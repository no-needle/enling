"""解析抖店 ``getSchema`` 返回的类目属性定义。

平台把属性放在 ``data.model.category_properties.items``，每个属性包含名称、必填、
控件类型、可选值、平台预填值及 ``additions`` 扩展。本模块同时保留原始对象，并把
常用字段整理成适合 Excel 阅读的行；未知扩展字段继续留在“完整定义（JSON）”中。

标准库用途：
- ``json``：把完整属性/选项对象序列化进单元格，保证信息不丢；
- ``typing``：类型标注。
"""

from __future__ import annotations

# json：原样保存平台返回的未知扩展字段。
import json

# typing：类型标注。
from typing import Any


class SchemaError(Exception):
    """getSchema 响应缺少属性结构、类目不一致或响应格式异常。"""


PROPERTY_COLUMNS = [
    "序号",
    "属性ID",
    "属性名称",
    "属性分组",
    "是否必填",
    "平台类型",
    "控件类型",
    "是否多选",
    "可自定义",
    "最大数量",
    "最大长度",
    "平台预填值",
    "可选值（名称）",
    "属性说明",
    "平台提示",
    "平台状态",
    "规则（平台原字段）",
    "填写值",
    "完整定义（JSON）",
]

OPTION_COLUMNS = [
    "属性ID",
    "属性名称",
    "选项ID",
    "选项名称",
    "父级选项路径",
    "选项来源",
    "是否启用",
    "原始选项（JSON）",
]


def _first_value(mapping: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """按候选字段顺序取首个非空值，兼容平台不同类目的字段命名差异。"""
    for key in keys:
        value = mapping.get(key)
        if value not in (None, ""):
            return value
    return ""


def _truthy(value: Any) -> bool:
    """识别平台布尔标记的常见序列化形式。"""
    text = str(value).strip().lower()
    return value is True or text in {"1", "true", "yes", "y", "on"}


def _yes_no(value: Any) -> str:
    """把平台中 1/true/字符串等真值统一成中文用于表格阅读。"""
    return "是" if _truthy(value) else "否"


def _text_value(value: Any) -> str:
    """将任意平台字段转成可读文本；对象和数组保留 JSON 形式。"""
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _format_value_rows(rows: Any) -> str:
    """格式化平台预填值，同时保留名称和 ID，便于直接核对值行。"""
    if not isinstance(rows, list):
        return ""
    parts: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = _text_value(row.get("value_name") or row.get("text") or row.get("name"))
        value_id = _text_value(row.get("value_id") or row.get("id"))
        if name and value_id:
            parts.append(f"{name}（ID:{value_id}）")
        elif name:
            parts.append(name)
        elif value_id:
            parts.append(f"ID:{value_id}")
    return "；".join(parts)


def _ui_type_cn(ui_type: str) -> str:
    """仅做阅读翻译；实际提交结构以平台原始类型和完整定义为依据。"""
    normalized = ui_type.strip().lower()
    if "multi" in normalized:
        return "多选/多值"
    if "select" in normalized or normalized in {"dropdown", "radio"}:
        return "单选/下拉"
    if "text" in normalized or "input" in normalized:
        return "文本输入"
    if "date" in normalized:
        return "日期"
    if "number" in normalized or "int" in normalized or "float" in normalized:
        return "数值"
    return ui_type or ""


def _is_multi(ui_type: str, additions: dict[str, Any], item: dict[str, Any]) -> bool:
    """依据控件类型或显式多选字段判断是否允许配置多个值。"""
    if "multi" in ui_type.lower():
        return True
    for source in (additions, item):
        for key in ("multiple", "is_multi", "multi_select", "isMultiple"):
            if _yes_no(source.get(key)) == "是":
                return True
    return False


def _max_select(value: Any) -> Any:
    """最大数量保留原值，空值不人为填 0，避免误解为禁止填写。"""
    if isinstance(value, (bool, dict, list)):
        return ""
    return value if value not in (None, "") else ""


def _limit_info(additions: dict[str, Any], item: dict[str, Any]) -> str:
    """收集常见限制字段；其余未知字段仍原样保留在完整定义 JSON 中。"""
    keys = (
        "max_num",
        "max_select",
        "max_count",
        "max_selected",
        "select_max",
        "min_num",
        "min_select",
        "max_length",
        "max_len",
        "limit",
        "max",
        "min",
    )
    result: dict[str, Any] = {}
    for source in (additions, item):
        for key in keys:
            value = source.get(key)
            if value not in (None, "") and key not in result:
                result[key] = value
    return json.dumps(result, ensure_ascii=False, separators=(",", ":")) if result else ""


def _rule_value(rules: Any, rule_type: str) -> Any:
    """从平台 ``rules`` 数组取指定规则的值，如 max_input_num / max_length。"""
    if not isinstance(rules, list):
        return ""
    for rule in rules:
        if isinstance(rule, dict) and str(rule.get("type") or "") == rule_type:
            value = rule.get("value")
            if value not in (None, ""):
                return value
    return ""


def _rules_text(rules: Any) -> str:
    """原样保存规则数组，避免用自定义字段覆盖平台的异步校验等未知规则。"""
    if not isinstance(rules, list) or not rules:
        return ""
    return json.dumps(rules, ensure_ascii=False, separators=(",", ":"))


def _platform_state(item: dict[str, Any]) -> str:
    """把 available/disabled/hidden 三个标记合并为可读的平台状态。"""
    states: list[str] = []
    if item.get("available") is False or str(item.get("available")).lower() == "false":
        states.append("不可用")
    if _truthy(item.get("disabled")):
        states.append("禁用")
    if _truthy(item.get("hidden")):
        states.append("隐藏")
    if states:
        return "；".join(states)
    if _truthy(item.get("available")) or item.get("available") is True:
        return "可用"
    return "未标注"


def _platform_tips(item: dict[str, Any]) -> str:
    """合并真实响应中的 placeholder 与 required_tips，重复文案只保留一次。"""
    texts: list[str] = []
    for key in ("placeholder", "required_tips"):
        value = _text_value(item.get(key)).strip()
        if value and value not in texts:
            texts.append(value)
    return "；".join(texts)


def _measure_value_entries(additions: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """展开 ``measure_templates[].value_modules[].value_options``。

    面料成分等 ``multi_value_measure`` 属性把主要枚举放在度量模板中，普通
    ``options`` 列表为空。这里记录来源模板和模块，保留原始选项对象不修改。
    """
    entries: list[tuple[dict[str, Any], dict[str, Any]]] = []
    templates = additions.get("measure_templates")
    if not isinstance(templates, list):
        return entries
    for template_index, template in enumerate(templates):
        if not isinstance(template, dict):
            continue
        modules = template.get("value_modules")
        if not isinstance(modules, list):
            continue
        for module_index, module in enumerate(modules):
            if not isinstance(module, dict):
                continue
            options = module.get("value_options")
            if not isinstance(options, list):
                continue
            context = {
                "template_index": template_index,
                "template_id": template.get("template_id", ""),
                "display_name": template.get("display_name") or "",
                "module_index": module_index,
                "module_id": module.get("module_id", ""),
                "input_type": module.get("input_type") or "",
            }
            for option in options:
                if isinstance(option, dict):
                    entries.append((context, option))
    return entries


def _option_context_text(context: dict[str, Any]) -> str:
    """生成度量选项来源说明。"""
    return (
        f"度量模板{context.get('template_id', '')} / "
        f"模块{context.get('module_id', '')}"
        f"（{context.get('input_type') or '未标注输入类型'}）"
    )


def _extract_prefill_values(data: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """合并整体预填表与属性项内预填值；单属性内联值优先用于展示。"""
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    properties = model.get("category_properties") if isinstance(model.get("category_properties"), dict) else {}
    values: dict[str, list[dict[str, Any]]] = {}
    whole = properties.get("value")
    if isinstance(whole, dict):
        for prop_id, rows in whole.items():
            if isinstance(rows, list):
                values[str(prop_id)] = [row for row in rows if isinstance(row, dict)]
    items = properties.get("items")
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            prop_id = str(item.get("id") or "").strip()
            rows = item.get("value")
            if prop_id and isinstance(rows, list):
                values[prop_id] = [row for row in rows if isinstance(row, dict)]
    return values


def parse_property_definitions(
    schema_body: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """返回 ``(属性汇总行, 选项明细行)``。

    每个属性都会保留完整原始定义；选项若含 children/sub_options 等嵌套结构，
    会逐层展开并记录父级名称路径。
    """
    data = schema_body.get("data") if isinstance(schema_body.get("data"), dict) else schema_body
    model = data.get("model") if isinstance(data, dict) and isinstance(data.get("model"), dict) else {}
    properties = model.get("category_properties") if isinstance(model.get("category_properties"), dict) else {}
    items = properties.get("items")
    if not isinstance(items, list):
        raise SchemaError("响应中缺少 data.model.category_properties.items 列表")

    prefills = _extract_prefill_values(data)
    property_rows: list[dict[str, Any]] = []
    option_rows: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        prop_id = str(item.get("id") or "").strip()
        label = str(item.get("label") or "").strip()
        additions = item.get("additions") if isinstance(item.get("additions"), dict) else {}
        ui_type = str(_first_value(additions, ("ui_type", "uiType")) or _first_value(item, ("ui_type", "uiType", "type")) or "")
        options = item.get("options") if isinstance(item.get("options"), list) else []
        rules = item.get("rules") if isinstance(item.get("rules"), list) else []
        measure_entries = _measure_value_entries(additions)
        option_names: list[str] = []

        def add_option_name(name: Any) -> None:
            text = str(name or "").strip()
            if text and text not in option_names:
                option_names.append(text)

        for opt in options:
            if isinstance(opt, dict):
                add_option_name(
                    _first_value(opt, ("value_name", "valueName", "name", "label", "value"))
                )
        for _, opt in measure_entries:
            add_option_name(
                _first_value(opt, ("label", "value_name", "valueName", "name", "value"))
            )

        max_select_raw = _first_value(
            additions,
            ("max_num", "max_select", "max_count", "max_selected", "select_max", "max"),
        )
        if not max_select_raw:
            max_select_raw = _first_value(item, ("max_num", "max_select", "max_count"))
        if not max_select_raw:
            max_select_raw = _rule_value(rules, "max_input_num")
        max_length = _first_value(additions, ("max_length", "max_len"))
        if not max_length:
            max_length = _first_value(item, ("max_length", "max_len"))
        if not max_length:
            max_length = _rule_value(rules, "max_length")
        description = _first_value(item, ("description", "desc", "tip", "tips", "remark", "explain", "help_text"))
        if not description:
            description = _first_value(additions, ("description", "desc", "tip", "tips", "remark", "explain", "help_text"))
        diy_type = _first_value(additions, ("diy_type", "diyType"))
        allowed_diy = _yes_no(diy_type)
        group_raw = additions.get("prop_group")
        if isinstance(group_raw, dict):
            group_name = str(group_raw.get("name") or group_raw.get("code") or "").strip()
        else:
            group_name = _text_value(group_raw).strip()

        inline_rows = item.get("value") if isinstance(item.get("value"), list) else None
        prefill_text = _format_value_rows(inline_rows if inline_rows is not None else prefills.get(prop_id))
        property_rows.append(
            {
                "序号": len(property_rows) + 1,
                "属性ID": prop_id,
                "属性名称": label,
                "属性分组": group_name,
                "是否必填": _yes_no(item.get("required")),
                "平台类型": ui_type,
                "控件类型": _ui_type_cn(ui_type),
                "是否多选": _yes_no(_is_multi(ui_type, additions, item)),
                "可自定义": allowed_diy,
                "最大数量": _max_select(max_select_raw),
                "最大长度": _max_select(max_length),
                "平台预填值": prefill_text,
                "可选值（名称）": "；".join(option_names),
                "属性说明": _text_value(description),
                "平台提示": _platform_tips(item),
                "平台状态": _platform_state(item),
                "规则（平台原字段）": _rules_text(rules),
                "填写值": "",
                "完整定义（JSON）": json.dumps(item, ensure_ascii=False, separators=(",", ":")),
                # 以下为内部辅助数据，Excel 输出时不会作为额外的用户列。
                "_limits": _limit_info(additions, item),
                "_options": options,
            }
        )

        def walk_options(
            children: list[Any],
            parent_names: list[str],
        ) -> None:
            for option in children:
                if not isinstance(option, dict):
                    continue
                option_id = str(_first_value(option, ("value_id", "valueId", "id")) or "")
                option_name = str(_first_value(option, ("value_name", "valueName", "name", "label", "value")) or "")
                explicit_disabled = option.get("disabled")
                if explicit_disabled is None:
                    explicit_disabled = option.get("enable")
                    enabled = "否" if explicit_disabled is not None and not _truthy(explicit_disabled) else "是" if explicit_disabled is not None else "未标注"
                else:
                    enabled = "否" if _truthy(explicit_disabled) else "是"
                option_rows.append(
                    {
                        "属性ID": prop_id,
                        "属性名称": label,
                        "选项ID": option_id,
                        "选项名称": option_name,
                        "父级选项路径": " > ".join(parent_names),
                        "选项来源": "属性选项",
                        "是否启用": enabled,
                        "原始选项（JSON）": json.dumps(option, ensure_ascii=False, separators=(",", ":")),
                    }
                )
                nested = None
                for key in ("children", "sub_options", "subOptions", "options", "child_options"):
                    if isinstance(option.get(key), list):
                        nested = option.get(key)
                        break
                if nested:
                    walk_options(nested, [*parent_names, option_name])

        walk_options(options, [])

        # 度量模板是真实类目（如面料材质）存储枚举的主要位置；必须单独展开。
        for context, option in measure_entries:
            option_id = str(_first_value(option, ("value_id", "valueId", "id")) or "")
            option_name = str(
                _first_value(option, ("label", "value_name", "valueName", "name", "value")) or ""
            )
            option_rows.append(
                {
                    "属性ID": prop_id,
                    "属性名称": label,
                    "选项ID": option_id,
                    "选项名称": option_name,
                    "父级选项路径": "",
                    "选项来源": _option_context_text(context),
                    "是否启用": "未标注",
                    "原始选项（JSON）": json.dumps(option, ensure_ascii=False, separators=(",", ":")),
                }
            )
    return property_rows, option_rows


def _category_ids_in_schema(data: dict[str, Any]) -> list[str]:
    """收集响应中可核验的叶子类目 ID，用于确认返回属性确实属于目标类目。"""
    found: list[str] = []

    def add(value: Any) -> None:
        if value not in (None, "", 0, "0"):
            text = str(value).strip()
            if text and text not in found:
                found.append(text)

    context = data.get("context") if isinstance(data.get("context"), dict) else {}
    add(context.get("category_id"))
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    category = model.get("goods_category") if isinstance(model.get("goods_category"), dict) else {}
    value = category.get("value") if isinstance(category.get("value"), dict) else category
    add(value.get("category_leaf_id"))
    add(value.get("category_id"))
    fourth = value.get("fourth_cid")
    if fourth not in (None, "", 0, "0"):
        add(fourth)
    else:
        add(value.get("third_cid"))
    return found


def validate_schema_body(
    body: dict[str, Any],
    expected_leaf_id: Any,
) -> dict[str, Any]:
    """校验响应业务状态、属性结构和目标类目 ID，返回规范化后的 ``data``。

    ``getSchema`` 可能返回 HTTP 200 但业务失败或空包。这里把缺结构、类目不符
    都视为本轮失败，避免把错误响应当成属性模板写进缓存。
    """
    if not isinstance(body, dict):
        raise SchemaError("getSchema 响应不是 JSON 对象")
    code = body.get("code", body.get("st"))
    if code is not None and str(code) not in {"0", "0.0"}:
        raise SchemaError(f"getSchema 业务失败：code={code} msg={body.get('msg')}")
    data = body.get("data")
    if not isinstance(data, dict):
        raise SchemaError("getSchema 响应缺少 data 对象")
    model = data.get("model")
    if not isinstance(model, dict):
        raise SchemaError("getSchema 响应缺少 data.model 对象")
    properties = model.get("category_properties")
    if not isinstance(properties, dict) or not isinstance(properties.get("items"), list):
        raise SchemaError("getSchema 响应缺少 category_properties.items 属性列表")
    returned_ids = _category_ids_in_schema(data)
    if not returned_ids:
        raise SchemaError("getSchema 响应未返回可核验的类目 ID")
    if str(expected_leaf_id) not in returned_ids:
        raise SchemaError(
            f"getSchema 返回类目 {returned_ids} 与目标叶子类目 {expected_leaf_id} 不一致"
        )
    return data
