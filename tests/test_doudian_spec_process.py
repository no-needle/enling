"""规格处理与风险 URL 解析单测。"""

from __future__ import annotations

from doudian.publish.risk import extract_risk_from_url
from doudian.publish.feishu.load import convert_spec_records, parse_attr_table_link
from doudian.publish.feishu.spec_process import process_products, process_specs_by_template


def test_extract_risk_from_url():
    url = (
        "https://fxg.jinritemai.com/api/check_version?"
        "msToken=abc%201&a_bogus=xyz%2F"
    )
    got = extract_risk_from_url(url)
    assert got is not None
    assert got["msToken"] == "abc 1"
    assert got["a_bogus"] == "xyz/"
    assert extract_risk_from_url("https://x/?msToken=1") is None


def test_parse_attr_table_link():
    link = (
        "https://waibabymother.feishu.cn/base/MPM2bmAuZaeQpys4JtMc5cA4ncg"
        "?table=tbl2KIZsun1RY4iJ"
    )
    app, table = parse_attr_table_link(link)
    assert app == "MPM2bmAuZaeQpys4JtMc5cA4ncg"
    assert table == "tbl2KIZsun1RY4iJ"


def test_convert_and_process_specs():
    records = [
        {
            "record_id": "r1",
            "fields": {
                "规格模版名称": "模版A",
                "规格参数1-名称": "数量",
                "规格参数1-选择": "10片",
                "价格": "9.9",
                "现货库存": "5",
                "是否上架": "是",
                "聚水潭_编码": "C1",
            },
        },
        {
            "record_id": "r2",
            "fields": {
                "规格模版名称": "模版A",
                "规格参数1-名称": "数量",
                "规格参数1-选择": "20片",
                "价格": "19.9",
                "现货库存": "3",
                "是否上架": "是",
                "聚水潭_编码": "C2",
            },
        },
    ]
    smap = convert_spec_records(records)
    assert "模版A" in smap
    code_map: dict = {}
    leaves = process_specs_by_template("模版A", smap, code_map, enable_code=False)
    assert "10片" in leaves
    assert leaves["10片"]["价格"] == 9.9

    products = process_products(
        [{"规格模版名称": "模版A", "链接长标题": "t"}],
        smap,
        {},
        enable_code=False,
    )
    assert "规格模板_list" in products[0]
    assert products[0]["规格参数名"] == ["数量"]
