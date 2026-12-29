# -*- coding: utf-8 -*-
"""金额单位与商品参考价（2026-12-07 修）。

两个 bug：

1. **同一分值用字符串传入会放大 100 倍**
   ``_as_cents`` 原来对整数按「分」直取，对字符串却 ``×100`` 当元解析。
   于是 ``售价=1990`` 得到拼单价 39.80 元，``售价="1990"`` 得到 3980.00 元 ——
   商品没变，只是上游 JSON 类型变了。
   现在：裸键（``售价`` / ``价格`` / ``price``）一律按分，且必须是整分；
   要按元给就用 ``售价元``（Decimal ×100，四舍五入到分）。

2. **多 SKU 参考价在最终 SKU 生成前就算完了**
   参考价按首个 SKU 算完后，``_build_multi_skus`` 才用逐行定价的一批 SKU 替换
   列表，于是行价 90 元那条的单买价变成 360 元、market 还停在 80 元，
   违反「参考价必须高于单买价」。现在 market 在 skus 定稿后才算。
"""

from __future__ import annotations

import pytest

from applications.pdd_publish.src import pipeline
from applications.pdd_publish.src.pipeline import PublishError


# ── 金额单位 ───────────────────────────────────────────────────────


def test_cents_accepts_int_and_numeric_string_alike():
    """1990 分，int / 字符串 / 千分位字符串必须是同一个结果。"""
    assert pipeline._as_cents(1990, key="售价") == 1990
    assert pipeline._as_cents("1990", key="售价") == 1990
    assert pipeline._as_cents("1,990", key="售价") == 1990


def test_cents_rejects_fractional_value():
    """分字段不允许小数：错误信息要指路到「售价元」。"""
    with pytest.raises(PublishError) as excinfo:
        pipeline._as_cents("19.9", key="售价")

    message = str(excinfo.value)
    assert "必须是整数分" in message
    assert "售价元" in message


def test_money_reads_cents_and_yuan_keys_separately():
    """裸键按分、带元后缀的键按元（Decimal，不丢精度）。"""
    assert pipeline._money({"售价": 1990}, cents_keys=("售价",), yuan_keys=("售价元",), key="售价") == 1990
    assert pipeline._money({"售价元": 19.9}, cents_keys=("售价",), yuan_keys=("售价元",), key="售价") == 1990
    assert pipeline._money({"售价元": "1,999.99"}, cents_keys=("售价",), yuan_keys=("售价元",), key="售价") == 199999


def test_single_sku_price_same_for_int_and_string():
    """bug 复现点：同一个分值，int 与字符串生成的 SKU 必须一致。"""
    sku_int = pipeline._build_skus({"售价": 1990})[0]
    sku_str = pipeline._build_skus({"售价": "1990"})[0]

    assert sku_int.multi_price == sku_str.multi_price == 3980
    assert sku_int.price == sku_str.price == 7960


# ── 参考价跟随最终 SKU ─────────────────────────────────────────────


def _fake_multi_skus() -> list:
    """两条行价不同的 SKU：单买价 40 元 / 360 元。"""
    return [
        pipeline.Sku(price=4000, multi_price=2000, quantity=2000, weight=500),
        pipeline.Sku(price=36000, multi_price=18000, quantity=2000, weight=500),
    ]


def _draft_for_market() -> object:
    task = {
        "售价": 1000,              # 原价 10 元（分）
        "cat_id": 15394,
        "cat_ids": [15394],
        "cats": ["A", "B", "C", None],
        "主图": ["https://pfs.pinduoduo.com/demo.jpg"],
        "cost_template_id": 1,      # 给死值，别让运费模板查询发请求
    }
    return pipeline.build_draft_from_task_params(task, client=object())


def test_market_price_covers_highest_multi_sku(monkeypatch):
    """参考价必须高于最终最高单买价（否则 submit 报「参考价必须大于单买价」）。"""
    monkeypatch.setattr(pipeline, "_build_multi_skus", lambda *a, **kw: _fake_multi_skus())

    draft = _draft_for_market()

    highest_single = max(sku.price for sku in draft.skus)
    assert highest_single == 36000
    assert draft.market_price > highest_single
    assert draft.market_price >= 37000
