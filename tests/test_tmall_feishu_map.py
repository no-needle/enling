# -*- coding: utf-8 -*-
"""飞书映射：类目路径 / 属性去星 / 探针缺省仅 opt-in。"""

import pytest

from tmall.publish.category_page import PublishError
from tmall.publish.feishu_map import (
    DEFAULT_PROBE_ATTRS,
    field_text,
    map_prepare_to_publish,
    parse_category_path,
    strip_attr_star,
)


def test_parse_category_path_variants():
    assert parse_category_path("母婴 > 孕妇装/孕产用品 > 本色刀纸") == [
        "母婴",
        "孕妇装/孕产用品",
        "本色刀纸",
    ]
    assert parse_category_path("a＞b›c") == ["a", "b", "c"]


def test_strip_attr_star():
    assert strip_attr_star("*是否有护翼*") == "是否有护翼"
    assert field_text([{"text": "哇爱"}]) == "哇爱"


def test_map_prepare_probe_defaults_opt_in(tmp_path):
    task = {
        "链接长标题": "联调标题很长很长",
        "产品短标题": "短标题",
        "完整类目": "母婴>本色刀纸",
        "品牌": "",
        "素材主图": [
            {
                "name": "skip-download.jpg",
                "mimeType": "image/jpeg",
                "attachmentToken": "tok",
            }
        ],
    }
    mapped = map_prepare_to_publish(
        task,
        workdir=tmp_path,
        download_media=False,
        use_probe_defaults=True,
    )
    assert mapped["title"] == "联调标题很长很长"
    assert mapped["brand"] == "哇爱"
    assert mapped["attrs"]["是否有护翼"] == DEFAULT_PROBE_ATTRS["是否有护翼"]
    assert mapped["skus"][0]["price"] == 99
    assert mapped["use_probe_defaults"] is True
    assert any("品牌" in x for x in mapped["defaults_used"])


def test_map_prepare_rejects_missing_brand_without_probe(tmp_path):
    task = {
        "链接长标题": "标题",
        "完整类目": "母婴>本色刀纸",
        "规格模板_list": [{"价格": 10, "库存": 1}],
    }
    with pytest.raises(PublishError, match="品牌"):
        map_prepare_to_publish(task, workdir=tmp_path, download_media=False)


def test_map_prepare_multi_sku_takes_first(tmp_path):
    task = {
        "链接长标题": "标题",
        "完整类目": "母婴>本色刀纸",
        "品牌": "哇爱",
        "规格模板_list": [
            {"价格": 10, "库存": 1},
            {"价格": 20, "库存": 2},
        ],
    }
    mapped = map_prepare_to_publish(task, workdir=tmp_path, download_media=False)
    assert len(mapped["skus"]) == 1
    assert mapped["skus"][0]["price"] == 10
    assert any("多规格" in x for x in mapped["defaults_used"])


def test_map_prepare_doudian_shaped_spec_dict(tmp_path):
    task = {
        "链接长标题": "标题",
        "完整类目": "母婴>本色刀纸",
        "品牌": "哇爱",
        "规格模板_list": {
            "大卷": {
                "价格": 29.9,
                "现货库存": 100,
                "聚水潭_编码": "SKU-A",
                "是否上架": "是",
            },
            "跳过": {
                "价格": 1,
                "现货库存": 1,
                "是否上架": "否",
            },
        },
    }
    mapped = map_prepare_to_publish(task, workdir=tmp_path, download_media=False)
    assert mapped["skus"][0]["price"] == 29.9
    assert mapped["skus"][0]["quantity"] == 100
    assert mapped["skus"][0]["outer_id"] == "SKU-A"


def test_map_prepare_keeps_explicit_zero_price(tmp_path):
    """显式 0 元不再被改成 99；交下游校验失败。"""
    task = {
        "链接长标题": "标题",
        "完整类目": "母婴>本色刀纸",
        "品牌": "哇爱",
        "规格模板_list": [{"价格": 0, "库存": 1}],
    }
    mapped = map_prepare_to_publish(task, workdir=tmp_path, download_media=False)
    assert mapped["skus"][0]["price"] == 0
    assert mapped["attrs"].get("是否有护翼") is None
