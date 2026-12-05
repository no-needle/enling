# -*- coding: utf-8 -*-
"""规格阶梯价单测：``规格倍数`` 列表/字典写法与多 SKU 价格换算。

不联网：类目规格名/候选值都由 monkeypatch 顶掉，只验证价格倍数与库存分配。
"""

from unittest.mock import Mock

import pytest

from pdd import spec
from pdd.publish import pipeline


@pytest.fixture
def spec_env(monkeypatch):
    """假类目规格：只有一个规格名「数量」，候选值 1件/2件/4件/8件。"""

    name = spec.SpecName(id=77001, name="数量", is_recommended=True)

    def fake_names(client, cat_id):
        return [name]

    def fake_selections(task, names, *, max_groups=3):
        values = task["规格参数1-选择"]
        return [(name, [v.strip() for v in values.split(",")])]

    def fake_combos(selections):
        _, values = selections[0]
        return [
            [spec.SpecValue(parent_id=name.id, parent_name=name.name, spec_name=value)]
            for value in values
        ]

    monkeypatch.setattr(spec, "list_spec_names", fake_names)
    monkeypatch.setattr(spec, "parse_spec_selections", fake_selections)
    monkeypatch.setattr(spec, "build_spec_combinations", fake_combos)
    return name


@pytest.mark.parametrize("raw,expected", [
    ([1, 2, 4, 8], [1.0, 2.0, 4.0, 8.0]),
    ({"1件": 1, "2件": 2, "4件": 4, "8件": 8}, [1.0, 2.0, 4.0, 8.0]),
    (3, [3.0, 3.0, 3.0, 3.0]),
    (None, [1.0, 1.0, 1.0, 1.0]),
])
def test_multiplier_forms(raw, expected):
    name = spec.SpecName(id=1, name="数量")
    selections = [(name, ["1件", "2件", "4件", "8件"])]
    task = {"规格倍数": raw} if raw is not None else {}
    assert pipeline._sku_multipliers(task, selections, 4) == expected


def test_multi_skus_apply_multiplier(spec_env):
    """规格倍数 1/2/4/8 放大**原价**，再过三档价（拼单×2 / 单买×4）。"""
    task = {
        "规格参数1-名称": "数量",
        "规格参数1-选择": "1件,2件,4件,8件",
        "规格倍数": [1, 2, 4, 8],
        "库存": 100,
        "重量克": 200,
    }
    skus = pipeline._build_multi_skus(
        task, Mock(), 14883,
        base_cents=990,           # 原价 9.90 元
        total_quantity=100,
        weight_g=200,
    )
    # 拼单价 = 原价 × 规格倍数 × 2；单买价 = 原价 × 规格倍数 × 4
    assert [s.multi_price for s in skus] == [1980, 3960, 7920, 15840]
    assert [s.price for s in skus] == [3960, 7920, 15840, 31680]
    assert sum(s.quantity for s in skus) == 100
    assert skus[0].quantity == 25 and skus[3].quantity == 25
    # 单买价必须 ≥ 拼单价 + 100 分（平台硬规则）
    assert all(s.price >= s.multi_price + 100 for s in skus)
    assert all(s.weight == 200 for s in skus)
    assert [combo.to_dict()["spec_name"] for combo in skus[1].spec] == ["2件"]


def test_multi_skus_scale_weight_when_asked(spec_env):
    task = {
        "规格参数1-名称": "数量",
        "规格参数1-选择": "1件,2件",
        "规格倍数": {"1件": 1, "2件": 2},
        "规格倍数计重量": "true",
        "库存": 10,
        "重量克": 200,
    }
    skus = pipeline._build_multi_skus(
        task, Mock(), 14883, base_cents=990, total_quantity=10, weight_g=200,
    )
    assert [s.weight for s in skus] == [200, 400]
