# -*- coding: utf-8 -*-
"""规格行收集（不连库）。"""

from __future__ import annotations

from doudian.publish.feishu.spec_db import (
    collect_spec_rows_from_product,
    product_link_row_from_product,
)


def test_collect_spec_rows_from_product():
    product = {
        "规格模版名称": "本色刀纸_抖音_规格_20261018062",
        "规格模板_list": {
            "刀纸250g4包【2斤】": {
                "规格模版名称": "本色刀纸_抖音_规格_20261018062",
                "是否上架": "是",
                "聚水潭_编码": "BENSEDZ20221125031000G",
                "现货库存": 1000,
                "价格": 19.9,
                "规格参数1-选择": "刀纸250g4包【2斤】",
            },
            "跳过": {
                "是否上架": "否",
                "规格参数1-选择": "x",
                "价格": 1,
                "现货库存": 1,
            },
        },
    }
    rows = collect_spec_rows_from_product(product)
    assert len(rows) == 1
    assert rows[0]["规格参数1_选择"] == "刀纸250g4包【2斤】"
    assert rows[0]["聚水潭_编码"] == "BENSEDZ20221125031000G"
    assert rows[0]["价格"] == 19.9


def test_product_link_row_from_product():
    product = {
        "链接编号": "LBLJ2026112519194",
        "销售渠道": "抖音",
        "销售产品": "本色刀纸",
        "渠道类目": "待产用品",
        "销售店铺": "哇爱昶安母婴专卖店",
        "运费模版": "抖音运费模板【金豪炜0902】",
        "属性模版名称": "本色刀纸_抖音_待产用品_2026101809",
        "规格模版名称": "本色刀纸_抖音_规格_20261018062",
        "完整类目": "母婴用品>孕产妇用品>待产用品",
        "品牌": "哇爱",
        "链接长标题": "长标题",
        "产品短标题": "短标题",
    }
    row = product_link_row_from_product(
        product,
        product_link="https://example.com/p/1",
        publish_time="2026-11-25 12:00:00",
    )
    assert row["链接编号"] == "LBLJ2026112519194"
    assert row["1级类目"] == "母婴用品"
    assert row["3级类目"] == "待产用品"
    assert row["上架状态"] == "已上架"
    assert row["商品链接"] == "https://example.com/p/1"
