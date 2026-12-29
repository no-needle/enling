# -*- coding: utf-8 -*-
"""拼多多多 SKU：**组合必须来自规格明细行**，不能凭空笛卡尔积（2026-12-07 修）。

背景（bug）
-----------
``_build_multi_skus`` 用 ``build_spec_combinations`` 的笛卡尔积当 SKU 列表：
款式[A,B] × 尺寸[M,L] 必得 4 个组合。但飞书「规格模板_list」是**一行一个真实
在售组合**，源表只填 A/M、B/L 时，A/L、B/M 就是编出来的 —— 没有聚水潭编码、
没有价格，库存只能吃默认 2000，上线后店铺里多出两个本不存在的可售规格。

修复后的口径
------------
1. 有明细表 → 只保留明细行里存在的组合；
2. 一条都对不上 → 抛错（顶层「规格参数N-选择」与明细行口径不一致）；
3. 部分缺失 → 默认跳过 + warning；``规格组合严格`` 为真时抛错；
4. 价格倍数按「组合的第一组规格值」查表，不再按组合下标取（两维时下标必错）。

用例全部离线：``list_spec_names`` / ``register_spec_group`` 用替身。
"""

from __future__ import annotations

import pytest

from applications.pdd_publish.src import pipeline
from applications.pdd_publish.src.pipeline import PublishError
from pdd.spec import SpecName

_SPEC_ID = 6104073234


def _row(style: str, size: str, price: float, sn: str) -> dict:
    return {
        "规格参数1-名称": "款式",
        "规格参数1-选择": style,
        "规格参数2-名称": "尺寸",
        "规格参数2-选择": size,
        "价格": price,
        "现货库存": 100,
        "聚水潭_编码": sn,
    }


def _task(rows: list[dict], *, styles=("A", "B"), sizes=("M", "L"), **extra) -> dict:
    task = {
        "规格参数1-名称": "款式",
        "规格参数1-选择": list(styles),
        "规格参数2-名称": "尺寸",
        "规格参数2-选择": list(sizes),
        "规格模板_list": {
            "|".join([row["规格参数1-选择"], row["规格参数2-选择"]]): row for row in rows
        },
    }
    task.update(extra)
    return task


@pytest.fixture(autouse=True)
def _stub_spec_api(monkeypatch):
    monkeypatch.setattr(
        "pdd.spec.list_spec_names",
        lambda client, cat_id: [
            SpecName(id=1218, name="款式"),
            SpecName(id=1216, name="尺寸"),
        ],
    )
    monkeypatch.setattr(
        "pdd.spec.register_spec_group",
        lambda client, *, cat_id, parent_id, name: _SPEC_ID,
    )


def _build(task: dict, *, base_cents: int = 1000) -> list:
    return pipeline._build_multi_skus(
        task,
        None,
        15394,
        base_cents=base_cents,
        total_quantity=2000,
        weight_g=500,
    )


def _names(skus: list) -> list[str]:
    return ["/".join(v.spec_name for v in sku.spec) for sku in skus]


def test_only_rows_present_in_sheet_are_kept():
    """源表只有 A/M、B/L → 只出 2 条 SKU，不能凭空造 A/L、B/M。"""
    task = _task([_row("A", "M", 10, "AM"), _row("B", "L", 20, "BL")])

    skus = _build(task)

    assert _names(skus) == ["A/M", "B/L"]
    assert [s.out_sku_sn for s in skus] == ["AM", "BL"]
    assert "A/L" not in _names(skus)
    assert "B/M" not in _names(skus)


def test_extra_combinations_carry_no_fake_stock_or_price():
    """被裁掉的组合不能以「编码空 + 默认库存」的形式混进来。"""
    task = _task([_row("A", "M", 10, "AM"), _row("B", "L", 20, "BL")])

    skus = _build(task)

    assert len(skus) == 2
    assert all(sku.out_sku_sn for sku in skus)   # 每条都有真实编码


def test_two_dim_row_prices_and_multipliers_align():
    """两维 + 行价 + 按第一组值配的倍数：价格倍数不能串到别的组合。"""
    task = _task(
        [_row("A", "M", 10, "AM"), _row("B", "L", 10, "BL")],
        **{"规格倍数": {"A": 1, "B": 2}},
    )

    skus = _build(task)

    # A 组基准 10 元 → 拼单 20 元；B 组基准 10 元 × 2 → 拼单 40 元
    assert [s.multi_price for s in skus] == [2000, 4000]


def test_missing_combination_is_rejected_in_strict_mode():
    """严格模式：表里缺组合就报错，让运营补齐，而不是静默少卖或多卖。"""
    task = _task(
        [_row("A", "M", 10, "AM"), _row("B", "L", 20, "BL")],
        **{"规格组合严格": True},
    )

    with pytest.raises(PublishError) as excinfo:
        _build(task)

    message = str(excinfo.value)
    assert "规格组合严格" in message
    assert "A/L" in message or "B/M" in message


def test_unrelated_rows_raise_instead_of_generating_fake_skus():
    """明细行的键与顶层规格值完全不同 → 报错，不要退化成全虚构 SKU。"""
    task = _task(
        [_row("X", "M", 10, "XM"), _row("Y", "L", 20, "YL")],
        styles=("A", "B"),
        sizes=("M", "L"),
    )

    with pytest.raises(PublishError) as excinfo:
        _build(task)

    assert "完全对不上" in str(excinfo.value)


def test_single_dimension_rows_still_work():
    """单维规格不受影响：3 行 → 3 条 SKU。"""
    task = {
        "规格参数1-名称": "款式",
        "规格参数1-选择": ["1件", "2件", "4件"],
        "规格模板_list": {
            "1件": {"规格参数1-选择": "1件", "价格": 10, "聚水潭_编码": "S1"},
            "2件": {"规格参数1-选择": "2件", "价格": 20, "聚水潭_编码": "S2"},
            "4件": {"规格参数1-选择": "4件", "价格": 40, "聚水潭_编码": "S3"},
        },
    }

    skus = _build(task)

    assert _names(skus) == ["1件", "2件", "4件"]
    assert [s.multi_price for s in skus] == [2000, 4000, 8000]
