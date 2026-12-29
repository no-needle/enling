# -*- coding: utf-8 -*-
"""天猫多规格：飞书映射叶子名 + form_build customSaleProp/sku 对齐实抓。"""

from __future__ import annotations

from applications.tmall_publish.src.feishu_map import _normalize_skus, map_prepare_to_publish
from tmall.publish.form_build import (
    _custom_sale_prop_value,
    build_form_values,
)
from tmall.publish.category_page import PublishError

import pytest


def test_normalize_skus_keeps_doudian_dict_leaf_names():
    raw = {
        "1盒": {"价格": 15.9, "现货库存": 1000, "聚水潭_编码": "A1"},
        "2盒": {"价格": 29.9, "现货库存": 1000, "聚水潭_编码": "A2"},
    }
    skus = _normalize_skus(raw)
    assert [s["name"] for s in skus] == ["1盒", "2盒"]
    assert skus[0]["price"] == 15.9
    assert skus[1]["outer_id"] == "A2"


def test_map_prepare_allows_multi_sku():
    task = {
        "链接长标题": "哇爱产妇卫生巾测试标题足够长",
        "产品短标题": "哇爱柔软护垫",
        "完整类目": "孕妇装/孕产妇用品/营养>待产用品>产妇卫生巾",
        "品牌": "哇爱",
        "规格模板_list": {
            "1盒": {"价格": 15.9, "现货库存": 10, "聚水潭_编码": "S1"},
            "2盒": {"价格": 29.9, "现货库存": 20, "聚水潭_编码": "S2"},
            "3盒【推荐】": {"价格": 39.9, "现货库存": 30, "聚水潭_编码": "S3"},
        },
        "上架属性": {},
        "素材主图": [
            {
                "name": "1.jpg",
                "attachmentToken": "tok",
                "extra": "bitablePerm",
            }
        ],
    }
    mapped = map_prepare_to_publish(task, download_media=False)
    assert mapped["capability"]["multi_sku"] is True
    assert mapped["capability"]["sku_count"] == 3
    assert len(mapped["skus"]) == 3
    assert mapped["skus"][2]["name"] == "3盒【推荐】"


def test_custom_sale_prop_value_stable_negative():
    a = _custom_sale_prop_value("1盒")
    b = _custom_sale_prop_value("1盒")
    c = _custom_sale_prop_value("2盒")
    assert a == b
    assert a < 0
    assert a != c


def test_build_form_values_multi_sku_custom_sale_prop():
    schema = {
        "global": {"catId": "121414004", "id": 1104007583218},
        "form_values": {},
        "cat_id": "121414004",
    }
    mapped = {
        "title": "哇爱产妇卫生巾孕妇护垫柔软舒适透气",
        "shopping_title": "哇爱柔软加长护垫",
        "brand": "哇爱",
        "skus": [
            {"name": "1盒", "price": 15.9, "quantity": 1000, "outer_id": "O1"},
            {"name": "2盒", "price": 29.9, "quantity": 1000, "outer_id": "O2"},
            {"name": "3盒【推荐】", "price": 39.9, "quantity": 1000, "outer_id": "O3"},
            {"name": "6盒【常备】", "price": 78.9, "quantity": 1000, "outer_id": "O4"},
        ],
        "attrs": {},
    }
    image = {
        "url": "https://img.alicdn.com/imgextra/i1/x.jpg",
        "name": "1.jpg",
        "pix": "1200x1200",
        "size": 100,
    }
    fv = build_form_values(
        schema,
        mapped,
        image=image,
        shelf_to_warehouse=False,
    )
    assert fv["saleProp"] == {}
    assert isinstance(fv["customSaleProp"], list) and len(fv["customSaleProp"]) == 1
    prop = fv["customSaleProp"][0]
    assert prop["name"] == "custom_-1"
    assert prop["text"] == "商品规格"
    assert [x["text"] for x in prop["items"]] == [
        "1盒",
        "2盒",
        "3盒【推荐】",
        "6盒【常备】",
    ]
    assert len(fv["sku"]) == 4
    assert fv["sku"][0]["skuQuality"]["value"] == "mainSku"
    assert fv["sku"][1]["skuQuality"]["value"] == "multipleMainSku"
    # items.value 与 props.value 同源
    assert prop["items"][0]["value"] == fv["sku"][0]["props"][0]["value"]
    assert fv["sku"][0]["skuPrice"] == "15.90"
    assert fv["sku"][0]["skuStock"] == "1000"
    assert fv["price"] == 15.9
    assert fv["quantity"] == 4000
    assert "outerId" not in fv or fv.get("outerId") in (None, "")


def test_build_form_values_rejects_bad_price():
    schema = {"global": {"catId": "1", "id": 1}, "form_values": {}}
    mapped = {
        "title": "标题足够长用于测试通过",
        "shopping_title": "短标题十个字够了",
        "brand": "哇爱",
        "skus": [{"name": "1盒", "price": 0, "quantity": 1, "outer_id": ""}],
        "attrs": {},
    }
    image = {"url": "https://example.com/a.jpg", "name": "a.jpg"}
    with pytest.raises(PublishError, match="一口价必须大于 0"):
        build_form_values(schema, mapped, image=image)
