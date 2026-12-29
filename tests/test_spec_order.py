# -*- coding: utf-8 -*-
"""规格顺序：飞书行序 → 规格模板_list → PDD SKU 组合（2026-12-15 修）。

背景
----
飞书规格表已经按运营期望的顺序排好，但二维规格（如 颜色 × 尺码）在
``convert_spec_records`` 里先按第一维嵌套分组，拍平后顺序就变成
「按第一维分组」；上架时 ``build_spec_combinations`` 又是笛卡尔积顺序，
最终提交的 SKU 顺序和飞书明细行不一致。

修复：
1. 飞书记录叶子带 ``_row_order``（原始行序）；
2. ``flatten_spec_leaves`` 按 ``_row_order`` 重排；
3. ``_limit_combos_to_rows`` 按 ``规格模板_list`` 的行序输出组合。
"""

from __future__ import annotations

from types import SimpleNamespace

from domains.product.load import convert_spec_records
from domains.product.spec_process import process_specs_by_template
from applications.pdd_publish.src.pipeline import _limit_combos_to_rows


def _spec_record(template: str, color: str, size: str) -> dict:
    return {
        "record_id": f"rec-{color}-{size}",
        "fields": {
            "规格模版名称": template,
            "规格参数1-名称": "颜色",
            "规格参数1-选择": color,
            "规格参数2-名称": "尺码",
            "规格参数2-选择": size,
            "价格": 10,
            "现货库存": 100,
            "聚水潭_编码": f"{color}-{size}",
        },
    }


def test_two_level_spec_keeps_feishu_row_order():
    template = "款A"
    # 飞书里按「尺码优先」排序：红S、蓝S、红M、蓝M
    raw = [
        _spec_record(template, "红", "S"),
        _spec_record(template, "蓝", "S"),
        _spec_record(template, "红", "M"),
        _spec_record(template, "蓝", "M"),
    ]
    tree = convert_spec_records(raw)
    assert [row["_row_order"] for row in (
        tree[template]["红"]["S"], tree[template]["蓝"]["S"],
        tree[template]["红"]["M"], tree[template]["蓝"]["M"],
    )] == [0, 1, 2, 3]

    leaves = process_specs_by_template(
        template, tree, {}, enable_code=False
    )
    # 拍平后仍保持飞书行序，而不是按颜色分组变成 红S/红M/蓝S/蓝M
    assert list(leaves) == ["红-S", "蓝-S", "红-M", "蓝-M"]


def test_limit_combos_follows_spec_list_order():
    # 笛卡尔积顺序：A/1, A/2, B/1, B/2
    combos = [
        [SimpleNamespace(spec_name="A"), SimpleNamespace(spec_name="1")],
        [SimpleNamespace(spec_name="A"), SimpleNamespace(spec_name="2")],
        [SimpleNamespace(spec_name="B"), SimpleNamespace(spec_name="1")],
        [SimpleNamespace(spec_name="B"), SimpleNamespace(spec_name="2")],
    ]
    # 飞书行序：A/1, B/1, A/2, B/2（按第二维优先）
    row_index = {
        ("A", "1"): {},
        ("B", "1"): {},
        ("A", "2"): {},
        ("B", "2"): {},
    }

    kept, dropped = _limit_combos_to_rows(combos, row_index, {})

    assert not dropped
    assert [tuple(sv.spec_name for sv in c) for c in kept] == [
        ("A", "1"),
        ("B", "1"),
        ("A", "2"),
        ("B", "2"),
    ]
