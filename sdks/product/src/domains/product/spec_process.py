# -*- coding: utf-8 -*-
"""规格模版处理（对照影刀上架应用 module2）。

把飞书规格明细嵌套树 → ``规格模板_list``（扁平叶子，供 ``build_skus_from_product``）。
可选为「规格参数1-选择」追加随机编号，并回写 ``spec_code_map``。
"""

from __future__ import annotations

# random / string：生成四位大写编号。
import random
import string

# typing：商品与规格树。
from typing import Any


def generate_random_code(length: int = 4) -> str:
    """生成固定长度的大写字母编码。"""
    return "".join(random.choice(string.ascii_uppercase) for _ in range(length))


def generate_unique_code(
    used_codes: set[str] | list[str],
    length: int = 4,
    max_attempts: int = 10000,
) -> str:
    """生成不在 used_codes 中的随机编码。"""
    used = set(used_codes)
    for _ in range(max_attempts):
        code = generate_random_code(length)
        if code not in used:
            return code
    raise ValueError("无法生成不重复的编码，可能空间已满")


def flatten_spec_leaves(specs: dict[str, Any]) -> dict[str, Any]:
    """把单层/双层规格树拍平为「展示名 → 叶子 dict」。
    
    如果叶子带 ``_row_order``（来自飞书原始记录顺序），拍平后按它重排。
    二维规格在嵌套分组时会被整理成「按第一维分组」的顺序，不重排的话，
    运营在飞书里排好的行序到上架阶段就乱了（2026-12-15 修）。
    """
    result: dict[str, Any] = {}
    for key, value in (specs or {}).items():
        if key == "参数名" or not isinstance(value, dict):
            continue
        if "规格参数1-选择" in value:
            result[str(key)] = value
            continue
        for size_key, detail in value.items():
            if not isinstance(detail, dict):
                continue
            if "规格参数1-选择" not in detail:
                continue
            p1 = str(detail.get("规格参数1-选择") or "")
            p2 = str(detail.get("规格参数2-选择") or size_key)
            name = f"{p1}-{p2}" if p1 and p2 else (p1 or p2 or str(size_key))
            result[name] = detail
    return _order_leaves_by_row_order(result)


def _order_leaves_by_row_order(leaves: dict[str, Any]) -> dict[str, Any]:
    """按飞书原始行序重排叶子；没有完整 ``_row_order`` 时保持原顺序。"""
    if not leaves:
        return leaves
    ordered: list[tuple[int, str]] = []
    for key, value in leaves.items():
        order = value.get("_row_order") if isinstance(value, dict) else None
        if not isinstance(order, int):
            # 旧数据没有 _row_order：不猜顺序，直接保持当前顺序。
            return leaves
        ordered.append((order, key))
    ordered.sort(key=lambda item: item[0])
    return {key: leaves[key] for _order, key in ordered}


def process_specs_by_template(
    spec_template_name: str,
    spec_dict: dict[str, Any],
    spec_code_map: dict[str, list[Any]],
    *,
    enable_code: bool = True,
) -> dict[str, Any]:
    """取出模版下全部规格叶子；可选给参数1加统一随机后缀。"""
    specs = spec_dict.get(spec_template_name, {})
    if not isinstance(specs, dict):
        return {}

    if enable_code:
        used_codes = set(spec_code_map.get(spec_template_name, []) or [])
        new_code = generate_unique_code(used_codes)
        spec_code_map.setdefault(spec_template_name, []).append(new_code)
        suffix = new_code
    else:
        suffix = ""

    result: dict[str, Any] = {}
    for spec_key, spec_value in specs.items():
        if spec_key == "参数名" or not isinstance(spec_value, dict):
            continue

        if "规格参数1-选择" in spec_value:
            item = dict(spec_value)
            param1 = item.get("规格参数1-选择", "")
            item["规格参数1-选择"] = f"{param1}{suffix}"
            result_key = f"{spec_key}{suffix}" if enable_code else spec_key
            result[result_key] = item
            continue

        new_sizes: dict[str, Any] = {}
        for size_key, detail in spec_value.items():
            if not isinstance(detail, dict) or "规格参数1-选择" not in detail:
                continue
            item = dict(detail)
            param1 = item.get("规格参数1-选择", "")
            item["规格参数1-选择"] = f"{param1}{suffix}"
            new_sizes[size_key] = item
        if new_sizes:
            result_key = f"{spec_key}{suffix}" if enable_code else spec_key
            result[result_key] = new_sizes

    return flatten_spec_leaves(result)


def process_products(
    product_list: list[dict[str, Any]],
    spec_dict: dict[str, Any],
    spec_code_map: dict[str, list[Any]],
    *,
    enable_code: bool = True,
) -> list[dict[str, Any]]:
    """为每个商品挂上 ``规格参数名`` / ``规格模板_list``。"""
    result: list[dict[str, Any]] = []
    for product in product_list:
        new_product = dict(product)
        name = str(new_product.get("规格模版名称") or "")
        specs = spec_dict.get(name, {})
        if isinstance(specs, dict):
            new_product["规格参数名"] = specs.get("参数名", [])
        else:
            new_product["规格参数名"] = []
        new_product["规格模板_list"] = process_specs_by_template(
            name,
            spec_dict,
            spec_code_map,
            enable_code=enable_code,
        )
        result.append(new_product)
    return result
