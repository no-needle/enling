# -*- coding: utf-8 -*-
"""``build_body`` 不能把骨架里的样品属性带进报文（2026-12-07 修）。

背景（bug）
-----------
``_template.BASE_BODY`` 是照「婴童尿裤」那一单抓包做的骨架，里面原带 5 条
``goods_properties``：品牌「哇爱」、材质「冰丝(粘胶纤维)」，``template_pid`` 也属于
那个类目。而 ``commit.build_body`` 原来只在 ``draft.goods_properties`` 非空时才覆盖：

    if draft.goods_properties:
        overrides["goods_properties"] = ...

于是「该类目确实没有属性」或「属性映射一条都没命中」时，最终报文会原样带上
别人的品牌和材质 —— 而且 ``pipeline._assert_brand_qualified`` 校验的是**覆盖前**的
空列表，拦不住这次回填。

修复后：``build_body`` 无条件覆盖；骨架里的 ``goods_properties`` 也清成 ``[]``
（双重保障，防止有别的路径绕过 ``build_body`` 直接用 ``BASE_BODY``）。
"""

from __future__ import annotations

import json

from pdd.publish._template import BASE_BODY
from pdd.publish.commit import GoodsDraft, build_body
from applications.pdd_publish.src import pipeline

_SAMPLE_PROPERTY = {
    "template_pid": 342227,
    "template_module_id": 55533,
    "ref_pid": 310,
    "pid": 5,
    "vid": 14557,
    "value": "",
    "value_unit": "",
    "content": "哇爱",
}


def _draft(**kwargs) -> GoodsDraft:
    return GoodsDraft(goods_id=1, goods_commit_id="2", **kwargs)


def test_empty_properties_produce_empty_array():
    """空属性 → 报文里必须是空数组，不能回落到骨架的样品属性。"""
    body = build_body(_draft())

    assert body["goods_properties"] == []


def test_base_body_has_no_sample_attributes():
    """骨架里不能残留抓包商品的品牌/材质，否则任何一条漏覆盖路径都会中招。"""
    assert BASE_BODY["goods_properties"] == []

    text = json.dumps(BASE_BODY, ensure_ascii=False)
    assert "哇爱" not in text
    assert "冰丝" not in text


def test_draft_properties_are_written_verbatim():
    """有属性时按 draft 原样写入（含 template_pid / pid / vid / content）。"""
    body = build_body(_draft(goods_properties=[dict(_SAMPLE_PROPERTY)]))

    assert body["goods_properties"] == [_SAMPLE_PROPERTY]


def test_property_mapping_miss_keeps_body_empty():
    """复现 bug 场景：属性映射一条都没命中 → body 里不能出现品牌属性。"""
    computed = pipeline._build_properties({})  # 没有上架属性 / 品牌 / 映射
    assert computed == []

    body = build_body(_draft(goods_properties=computed))

    assert body["goods_properties"] == []
    assert "哇爱" not in json.dumps(body, ensure_ascii=False)


def test_body_does_not_pollute_base_body():
    """``build_body`` 返回的是深拷贝：改返回值不能污染骨架。"""
    body = build_body(_draft(goods_properties=[dict(_SAMPLE_PROPERTY)]))
    body["goods_properties"][0]["content"] = "改坏了"

    assert BASE_BODY["goods_properties"] == []
    assert build_body(_draft())["goods_properties"] == []
