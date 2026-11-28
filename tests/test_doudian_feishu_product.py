"""飞书商品适配 / 运费解析：纯函数单测。"""

from __future__ import annotations

from doudian.publish.feishu.product import (
    category_names_from_product,
    fill_category_properties,
    match_freight_id_from_options,
    parse_freight_template_list,
    parse_freight_template_options,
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
        {"运费模版": "【包邮模版】何云天20231026"},
        report=report,
    )
    assert fid == 52287938
    assert src.startswith("名称映射")


def test_resolve_freight_id_fuzzy_and_config_fallback():
    report: dict = {"warn": []}
    fid, src = resolve_freight_id_safe(
        {"运费模版": "何云天20231026"},
        report=report,
    )
    assert fid == 52287938
    assert "映射" in src

    report2: dict = {"warn": []}
    fid2, src2 = resolve_freight_id_safe(
        {"运费模版": ""},
        config={"freight_id": 52287938},
        report=report2,
    )
    assert fid2 == 52287938
    assert src2 == "配置.freight_id"


def test_parse_and_match_freight_template_options():
    body = {
        "code": 0,
        "data": {
            "model": {
                "freight_id": {
                    "options": [
                        {"label": "【包邮模版】何云天20231026", "value": "52287938"},
                        {"label": "包邮", "value": "0"},
                    ],
                    "value": "52287938",
                }
            }
        },
    }
    opts, pref = parse_freight_template_options(body)
    assert pref == "52287938"
    assert len(opts) == 2
    fid, src = match_freight_id_from_options("何云天20231026", opts, preferred_value=pref)
    assert fid == 52287938
    assert "options" in src


def test_parse_and_match_freight_template_list():
    body = {
        "code": 0,
        "data": {
            "count": 2,
            "list": [
                {
                    "id": 52287938,
                    "template_name": "【包邮模版】何云天20231026",
                    "shop_id": 54172187,
                },
                {
                    "id": 0,
                    "template_name": "包邮",
                    "shop_id": 0,
                },
            ],
        },
    }
    opts = parse_freight_template_list(body)
    assert opts[0]["value"] == "52287938"
    fid, src = match_freight_id_from_options("何云天20231026", opts)
    assert fid == 52287938
    assert "映射" in src or "options" in src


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
