# -*- coding: utf-8 -*-
"""拼多多多 SKU 价格：**规格行自己的「价格」必须生效**（2026-12-07 修）。

背景（bug）
-----------
``taskparam.normalize_doudian_task`` 在缺顶层售价时，只取**第一行**规格价格灌进
``售价元``；而 ``pipeline._build_multi_skus`` 生成多 SKU 时只用商品级
``base_cents`` × 规格倍数，从不读该规格行的「价格」。结果：1 件 10 元、2 件 20 元
的商品，两条 SKU 都会被算成同一个价（首行价）。

修复后的口径
------------
1. 该行有「价格」→ 用它当原价（元→分），再过 ``_price_tiers`` 展开三档；
2. 行价彼此不同 → 说明运营已按行定价，不再乘「规格倍数」（否则二次放大）；
3. 整列都没填 → 退回商品级 ``base_cents``（老行为，单规格表不受影响）；
4. 部分行有价、部分空 → 数据没填全，``_build_multi_skus`` 直接抛错（保存前终止）；
5. 填了但不是数字（``"10元"``）→ 抛错并点出是哪条规格。

这些用例全部离线：``list_spec_names`` / ``register_spec_group`` 用 monkeypatch
替身，不打网络。
"""

from __future__ import annotations

import pytest

from applications.pdd_publish.src import pipeline
from applications.pdd_publish.src.pipeline import PublishError
from pdd.spec import SpecName

# 用来表示「这一行没有『价格』这个键」（区别于显式填 null / 空串）。
_MISSING = object()

_SPEC_ID = 6104073234


def _task(prices: dict[str, object], *, multipliers: object = None) -> dict:
    """拼一份最小可用的 task：规格模板_list + 顶层规格名/取值。"""
    rows: dict[str, dict] = {}
    for value, price in prices.items():
        row = {
            "规格参数1-名称": "款式",
            "规格参数1-选择": value,
            "现货库存": 100,
            "聚水潭_编码": "SKU-" + value,
        }
        if price is not _MISSING:
            row["价格"] = price
        rows[value] = row
    task = {
        "规格模板_list": rows,
        "规格参数1-名称": "款式",
        "规格参数1-选择": list(prices),
    }
    if multipliers is not None:
        task["规格倍数"] = multipliers
    return task


@pytest.fixture(autouse=True)
def _stub_spec_api(monkeypatch):
    """把联网的两个规格接口换成替身（_build_multi_skus 内部是函数级 import）。"""
    monkeypatch.setattr(
        "pdd.spec.list_spec_names",
        lambda client, cat_id: [SpecName(id=1218, name="款式")],
    )
    monkeypatch.setattr(
        "pdd.spec.register_spec_group",
        lambda client, *, cat_id, parent_id, name: _SPEC_ID,
    )


def _build(task: dict, *, base_cents: int = 1000) -> list:
    return pipeline._build_multi_skus(
        task,
        None,  # client 只用于规格名/规格值登记，已被替身覆盖
        15394,
        base_cents=base_cents,
        total_quantity=2000,
        weight_g=500,
    )


def test_each_row_price_is_used():
    """1 件 10 元 / 2 件 20 元 → 两条 SKU 的拼单价必须不同。"""
    skus = _build(_task({"1件": 10, "2件": 20}))

    assert [s.multi_price for s in skus] == [2000, 4000]
    assert [s.price for s in skus] == [4000, 8000]


def test_row_price_overrides_base_cents():
    """行价存在时不吃商品级 base_cents（哪怕 base 给的是别的数）。"""
    skus = _build(_task({"1件": 10, "2件": 20}), base_cents=99900)

    assert [s.multi_price for s in skus] == [2000, 4000]


def test_same_row_price_keeps_multiplier_behaviour():
    """行价全都一样 = 统一基准价，仍按「规格倍数」放大（老口径不变）。"""
    skus = _build(_task({"1件": 10, "2件": 10}, multipliers=[1, 2]))

    assert [s.multi_price for s in skus] == [2000, 4000]


def test_distinct_row_prices_ignore_multiplier():
    """行价已经按行定价时，规格倍数不再叠加（避免二次放大成 40 元）。"""
    skus = _build(_task({"1件": 10, "2件": 20}, multipliers=[1, 2]))

    assert [s.multi_price for s in skus] == [2000, 4000]


def test_missing_row_price_falls_back_to_base():
    """整列都没填价 → 退回商品级 base_cents（单规格表的老行为）。"""
    skus = _build(_task({"1件": _MISSING, "2件": _MISSING}), base_cents=1000)

    assert [s.multi_price for s in skus] == [2000, 2000]


def test_partially_missing_price_raises():
    """一半有价一半空 = 数据没填全，保存前就应该失败。"""
    with pytest.raises(PublishError) as excinfo:
        _build(_task({"1件": 10, "2件": _MISSING}))

    message = str(excinfo.value)
    assert "没有填全" in message
    assert "2件" in message


def test_invalid_row_price_raises_with_spec_name():
    """行价写成「10元」这类 → 报错并点出规格，不要静默按 0 发出去。"""
    with pytest.raises(PublishError) as excinfo:
        _build(_task({"1件": "10元"}))

    message = str(excinfo.value)
    assert "不是合法金额" in message
    assert "1件" in message


def test_row_price_accepts_thousand_separator_and_string():
    """字符串价 + 千分位也要能解析（飞书文本列常见）。"""
    skus = _build(_task({"1件": "1,234.5"}))

    assert skus[0].multi_price == 246900  # 1234.5 元 → 123450 分 → ×2
