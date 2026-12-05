# -*- coding: utf-8 -*-
"""form_build：标题形态 / 详情 lite / 仓库 shelfTime / 防错。"""

import pytest

from tmall.publish.category_page import PublishError
from tmall.publish.form_build import build_form_values, merge_submit_json_body


def _schema():
    return {
        "cat_id": "121414004",
        "global": {"catId": "121414004", "id": 1106818912654, "userId": 1},
        "models": {
            "global": {
                "catId": 121414004,
                "id": 1106818912654,
                "userId": 1860852603,
                "gpfRenderTrace": "trace-x",
            }
        },
        "form_values": {
            "keyProp": {},
            "bindProp": {},
            "itemProp": {},
            "descRepublicOfSell": {
                "descPageCommitParam": {"userId": 1860852603, "itemId": 1106818912654},
                "descPageRenderParam": {"userId": 1860852603, "itemId": 1106818912654},
            },
            "tmExtractWay": {
                "etc": None,
                "logistics": {
                    "value": "1",
                    "buyer": {"value": "1", "template": {"value": "52799572370"}},
                },
                "value": ["2"],
            },
        },
        "keyProp": [],
        "bindProp": [],
        "itemProp": [],
    }


def test_title_and_desc_and_warehouse_shelf():
    mapped = {
        "title": "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心",
        "shopping_title": "哇爱加宽大卷干爽待产刀纸",
        "brand": "哇爱",
        "attrs": {
            "是否有护翼": {"value": 21959, "text": "否"},
            "产品类型": {"value": 6174474, "text": "产妇卫生巾"},
            "适用场景": [{"value": 19544012, "text": "产后护理"}],
        },
        "skus": [{"price": 19.9, "quantity": 2000, "outer_id": ""}],
        "raw": {},
    }
    image = {
        "url": "https://img.alicdn.com/imgextra/i1/x.jpg",
        "name": "01.jpg",
        "size": 1000,
        "pix": "1200x1200",
        "fileId": "1260308903910627877",
    }
    fv = build_form_values(_schema(), mapped, image=image, shelf_to_warehouse=True)
    assert fv["title"] == {
        "title": ["哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"]
    }
    assert fv["shopping_title"]["title"][0]
    assert 10 <= len(fv["shopping_title"]["title"][0]) <= 15
    assert fv["shelfTime"]["type"] == 2
    commit = fv["descRepublicOfSell"]["descPageCommitParam"]
    assert commit["opt"] == 2
    assert commit["changed"] is True
    assert "detailParam" in commit and "templateContent" in commit
    assert "O1CN" in commit["detailParam"] or "imgextra" in commit["detailParam"]


def test_merge_submit_json_body_includes_global():
    schema = _schema()
    fv = {"title": {"title": ["x"]}, "price": 1}
    merged = merge_submit_json_body(schema, fv)
    assert merged["id"] == 1106818912654
    assert merged["title"] == {"title": ["x"]}
    assert merged["icmp_global"]["gpfRenderTrace"] == "trace-x"


def _image():
    return {
        "url": "https://img.alicdn.com/imgextra/i1/x.jpg",
        "name": "01.jpg",
        "size": 1000,
        "pix": "1200x1200",
        "fileId": "1",
    }


def test_form_build_rejects_multi_sku():
    mapped = {
        "title": "标题要够长才行啊啊啊啊啊啊啊",
        "shopping_title": "短标题也要够十个字样",
        "brand": "哇爱",
        "skus": [
            {"price": 10, "quantity": 1},
            {"price": 20, "quantity": 2},
        ],
        "attrs": {},
        "raw": {},
    }
    with pytest.raises(PublishError, match="多规格"):
        build_form_values(_schema(), mapped, image=_image())


def test_form_build_rejects_missing_brand():
    mapped = {
        "title": "标题要够长才行啊啊啊啊啊啊啊",
        "shopping_title": "短标题也要够十个字样",
        "brand": "",
        "skus": [{"price": 10, "quantity": 1}],
        "attrs": {},
        "raw": {},
    }
    with pytest.raises(PublishError, match="品牌"):
        build_form_values(_schema(), mapped, image=_image())


def test_form_build_rejects_zero_price():
    mapped = {
        "title": "标题要够长才行啊啊啊啊啊啊啊",
        "shopping_title": "短标题也要够十个字样",
        "brand": "哇爱",
        "skus": [{"price": 0, "quantity": 1}],
        "attrs": {},
        "raw": {},
    }
    with pytest.raises(PublishError, match="一口价"):
        build_form_values(_schema(), mapped, image=_image())


def test_form_build_formal_shelf_type_zero():
    mapped = {
        "title": "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心",
        "shopping_title": "哇爱加宽大卷干爽待产刀纸",
        "brand": "哇爱",
        "attrs": {},
        "skus": [{"price": 19.9, "quantity": 100, "outer_id": "A1"}],
        "raw": {},
    }
    fv = build_form_values(
        _schema(), mapped, image=_image(), shelf_to_warehouse=False
    )
    assert fv["shelfTime"]["type"] == 0
    assert fv["price"] == 19.9
    assert fv["outerId"] == "A1"
