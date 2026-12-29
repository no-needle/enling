"""SKU 图：类目接口 10013「不支持设置SKU图」时去掉 sku_pic 再提交。"""

from applications.doudian_publish.src.pipeline import (
    _looks_like_sku_pic_unsupported,
    _strip_sku_pics_from_model,
)


def test_detect_sku_pic_unsupported_message():
    assert _looks_like_sku_pic_unsupported(
        "addWithSchema: /product/tproduct/addWithSchema 失败: "
        "code=10013 msg=不支持设置SKU图 (via browser status=200)"
    )
    assert not _looks_like_sku_pic_unsupported(
        "code=10013 msg=疑似通过非官方途径发品"
    )


def test_strip_sku_pics_from_wrapped_model():
    model = {
        "sku_detail": {
            "value": [
                {"price": "19.9", "sku_pic": ["https://a/1.jpg"]},
                {"price": "36.9", "sku_pic": ["https://a/2.jpg"]},
                {"price": "9.9"},
            ]
        }
    }
    assert _strip_sku_pics_from_model(model) == 2
    rows = model["sku_detail"]["value"]
    assert "sku_pic" not in rows[0]
    assert "sku_pic" not in rows[1]
    assert rows[0]["price"] == "19.9"
    assert _strip_sku_pics_from_model(model) == 0
