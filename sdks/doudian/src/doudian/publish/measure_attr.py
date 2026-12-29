# -*- coding: utf-8 -*-
"""类目度量属性（如面料材质）通用拼装。

背景
----
飞书「面料材质」常是 ``{"纤维名": "20", ...}`` 或同形 JSON 字符串。
若整段 JSON 当 DIY ``value_name`` 提交，抖店会报 10013「必须填写小数」
或「必须与 measure_info 匹配」。影刀成功包拆成多条 ``measure_info``
（模板 873：成分名 + 占比%）。

本模块不绑死「面料材质」四个字：只要值能解析成「名称 → 数值占比」映射，
就按度量结构提交；schema 若带 measure 模板则优先用模板里的 id。

相关知识点
----------
- ``measure_info.template_id`` / ``module_id`` / ``unit_id`` 来自 getSchema additions
- 影刀成功包：占比整数写 ``"20"``（不是 ``"20.0"``），且与 ``value_name`` 里的数字
  **同一串字**；平台会把 measure 拼成「名称+占比+%」再和 ``value_name`` 比对
"""

from __future__ import annotations

# json：解析飞书里整段 JSON 字符串。
import json

# re：从 value_name 拆「名称 + 百分比」。
import re

# typing：属性定义与提交行。
from typing import Any

__all__ = [
    "DEFAULT_COMPOSITION_TEMPLATE",
    "build_measure_property_values",
    "extract_measure_template",
    "format_measure_percent",
    "parse_composition_map",
    "percent_as_decimal",
]

# 影刀成功包（丝巾/披肩 785）默认度量模板；schema 无 additions 时回退。
DEFAULT_COMPOSITION_TEMPLATE: dict[str, Any] = {
    "template_id": 873,
    "name_module_id": 1854,
    "percent_module_id": 1855,
    "unit_id": 15,
    "unit_name": "%",
}

_PERCENT_IN_NAME = re.compile(
    r"^(?P<name>.+?)(?P<pct>\d+(?:\.\d+)?)\s*%\s*$"
)


def format_measure_percent(raw: Any) -> str:
    """占比写成与影刀成功包一致的文本。

    整数 ``20`` → ``"20"``；带小数 ``50.5`` → ``"50.5"``。
    同一串字同时用于 ``measure_info.values[].value`` 和 ``value_name``，
    避免出现 ``value_name=20%`` / measure=``20.0`` 对不上。
    """
    text = str(raw).strip().rstrip("%").strip()
    value = float(text)
    if value == int(value):
        return str(int(value))
    # 去掉多余尾零，保留真实小数位（50.50 → 50.5）。
    return f"{value:.10f}".rstrip("0").rstrip(".")


def percent_as_decimal(raw: Any) -> str:
    """兼容旧调用：返回一位小数。新组包请用 ``format_measure_percent``。"""
    text = str(raw).strip().rstrip("%").strip()
    value = float(text)
    return f"{value:.1f}"


def _looks_like_percent(raw: Any) -> bool:
    text = str(raw).strip().rstrip("%").strip()
    if not text:
        return False
    try:
        float(text)
    except ValueError:
        return False
    return True


def parse_composition_map(raw: Any) -> dict[str, str] | None:
    """把飞书/任务值解析成 ``{成分名: 占比原文}``；不是成分映射则返回 None。"""
    if raw is None or raw == "":
        return None

    candidate: Any = raw
    if isinstance(raw, list):
        if len(raw) == 1:
            candidate = raw[0]
        elif raw and all(isinstance(item, dict) and "measure_info" in item for item in raw):
            # 已经是度量提交行，交给上层保留。
            return None
        else:
            # 多条纯文本「名称20%」也可拼成映射。
            mapped: dict[str, str] = {}
            for item in raw:
                text = str(
                    item.get("text")
                    if isinstance(item, dict)
                    else item
                ).strip()
                hit = _PERCENT_IN_NAME.match(text)
                if not hit:
                    return None
                mapped[hit.group("name").strip()] = hit.group("pct")
            return mapped or None

    if isinstance(candidate, dict):
        # 飞书包装 {text: "..."} 不是成分映射。
        if "text" in candidate or "name" in candidate or "value_name" in candidate:
            text = str(
                candidate.get("text")
                or candidate.get("name")
                or candidate.get("value_name")
                or ""
            ).strip()
            return parse_composition_map(text) if text else None
        if "measure_info" in candidate:
            return None
        if not candidate:
            return None
        if all(_looks_like_percent(value) for value in candidate.values()):
            return {
                str(key).strip(): str(value).strip()
                for key, value in candidate.items()
                if str(key).strip()
            }
        return None

    text = str(candidate).strip()
    if not text:
        return None
    if text.startswith("{") and text.endswith("}"):
        try:
            loaded = json.loads(text)
        except json.JSONDecodeError:
            return None
        return parse_composition_map(loaded)
    hit = _PERCENT_IN_NAME.match(text)
    if hit:
        return {hit.group("name").strip(): hit.group("pct")}
    return None


def extract_measure_template(definition: dict[str, Any] | None) -> dict[str, Any]:
    """从属性定义 / additions 抽度量模板；缺省回退默认成分模板。"""
    out = dict(DEFAULT_COMPOSITION_TEMPLATE)
    if not isinstance(definition, dict):
        return out
    additions = definition.get("additions") or definition.get("measure") or {}
    if not isinstance(additions, dict):
        return out

    templates = (
        additions.get("measure_templates")
        or additions.get("measureTemplates")
        or additions.get("templates")
        or []
    )
    template = None
    if isinstance(templates, list) and templates:
        template = templates[0] if isinstance(templates[0], dict) else None
    elif isinstance(additions.get("measure_template"), dict):
        template = additions["measure_template"]
    elif isinstance(additions.get("template_id"), (int, str)):
        template = additions

    if not isinstance(template, dict):
        # 仅有 ui 标记时仍用默认模板，由调用方决定是否走度量路径。
        return out

    if template.get("template_id") not in (None, ""):
        out["template_id"] = int(template["template_id"])

    modules = template.get("modules") or template.get("values") or []
    name_module = None
    percent_module = None
    if isinstance(modules, list):
        for module in modules:
            if not isinstance(module, dict):
                continue
            mid = module.get("module_id") or module.get("id")
            units = module.get("units") or module.get("unit_list") or []
            if units and percent_module is None:
                percent_module = module
                unit = units[0] if isinstance(units[0], dict) else {}
                if unit.get("unit_id") not in (None, ""):
                    out["unit_id"] = int(unit["unit_id"])
                if unit.get("unit_name"):
                    out["unit_name"] = str(unit["unit_name"])
            elif name_module is None and mid not in (None, ""):
                name_module = module
    if name_module and name_module.get("module_id") not in (None, ""):
        out["name_module_id"] = int(name_module.get("module_id") or name_module.get("id"))
    elif name_module and name_module.get("id") not in (None, ""):
        out["name_module_id"] = int(name_module["id"])
    if percent_module:
        mid = percent_module.get("module_id") or percent_module.get("id")
        if mid not in (None, ""):
            out["percent_module_id"] = int(mid)
    return out


def build_measure_property_values(
    composition: dict[str, str],
    *,
    template: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """成分映射 → addWithSchema 的 category_properties 多值行。"""
    tpl = extract_measure_template(template)
    rows: list[dict[str, Any]] = []
    for name, pct in composition.items():
        fiber = str(name).strip()
        if not fiber:
            continue
        # 对齐影刀成功包：measure 里的占比与 value_name 数字必须逐字相同。
        pct_text = format_measure_percent(pct)
        rows.append(
            {
                "value_id": "",
                "value_name": f"{fiber}{pct_text}{tpl['unit_name']}",
                "measure_info": {
                    "template_id": int(tpl["template_id"]),
                    "values": [
                        {
                            "module_id": int(tpl["name_module_id"]),
                            "prefix": "",
                            "suffix": "",
                            "value": fiber,
                        },
                        {
                            "module_id": int(tpl["percent_module_id"]),
                            "prefix": "",
                            "suffix": "",
                            "value": pct_text,
                            "unit_id": int(tpl["unit_id"]),
                            "unit_name": str(tpl["unit_name"]),
                        },
                    ],
                },
            }
        )
    return rows
