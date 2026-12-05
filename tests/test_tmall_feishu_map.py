# -*- coding: utf-8 -*-
"""飞书映射：类目路径 / 属性去星 / 缺省联调值。"""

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


def test_map_prepare_applies_probe_defaults(tmp_path):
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
    mapped = map_prepare_to_publish(task, workdir=tmp_path, download_media=False)
    assert mapped["title"] == "联调标题很长很长"
    assert mapped["brand"] == "哇爱"
    assert mapped["attrs"]["是否有护翼"] == DEFAULT_PROBE_ATTRS["是否有护翼"]
    assert mapped["skus"][0]["price"] == 99
    assert any("品牌" in x for x in mapped["defaults_used"])
