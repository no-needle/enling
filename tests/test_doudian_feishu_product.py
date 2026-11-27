"""飞书商品适配 / 运费解析：纯函数单测。"""

from __future__ import annotations

from doudian.publish.feishu.product import (
    category_names_from_product,
    fill_category_properties,
    resolve_freight_id_safe,
)
from doudian.publish.pipeline import attach_product_identity, build_product_link


def test_category_names_from_full_path():
    assert category_names_from_product(
        {"完整类目": "母婴用品>孕产妇用品>待产用品"}
    ) == ["母婴用品", "孕产妇用品", "待产用品"]


def test_resolve_freight_id_from_name_map():
    report: dict = {"warn": []}
    fid, src = resolve_freight_id_safe(
        {"运费模版": "抖音运费模板【金豪炜0902】"},
        report=report,
    )
    assert fid == 471868194
    assert src.startswith("名称映射")


def test_resolve_freight_id_fuzzy_and_config_fallback():
    report: dict = {"warn": []}
    fid, src = resolve_freight_id_safe(
        {"运费模版": "金豪炜0902"},
        report=report,
    )
    assert fid == 471868194
    assert "映射" in src

    report2: dict = {"warn": []}
    fid2, src2 = resolve_freight_id_safe(
        {"运费模版": ""},
        config={"freight_id": 471868194},
        report=report2,
    )
    assert fid2 == 471868194
    assert src2 == "配置.freight_id"


def test_fill_category_properties_matches_label():
    defs = [
        {
            "id": "1687",
            "label": "品牌",
            "required": True,
            "options": [{"value_id": "1", "value_name": "哇爱"}],
        }
    ]
    props, warn = fill_category_properties(defs, {"品牌": "哇爱"})
    assert props["1687"][0]["value_name"] == "哇爱"
    assert not any("必填" in w for w in warn)


def test_build_product_link():
    url = build_product_link("3855579737938329914")
    assert "id=3855579737938329914" in url
    assert url.startswith("https://haohuo.jinritemai.com/")


def test_attach_product_identity():
    report: dict = {}
    attach_product_identity(report, 3855579737938329914)
    assert report["商品ID"] == "3855579737938329914"
    assert report["product_id"] == report["商品ID"]
    assert report["商品链接"] == report["product_url"]
    assert "id=3855579737938329914" in report["商品链接"]
