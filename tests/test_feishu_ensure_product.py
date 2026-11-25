"""用时补规格/属性（不连外网）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from doudian.publish.feishu.load import DoudianFeishuLoader, FeishuLoadError


def _loader() -> DoudianFeishuLoader:
    client = MagicMock()
    return DoudianFeishuLoader(
        app_token="app",
        product_table="tblP",
        spec_table="tblS",
        client=client,
    )


def test_ensure_specs_from_related_table():
    loader = _loader()
    loader.client.list_records.return_value = [
        {
            "record_id": "r1",
            "fields": {
                "规格模版名称": "模版A",
                "规格参数1-名称": "规格",
                "规格参数1-选择": "大号",
                "是否上架": "是",
                "价格": 9.9,
                "现货库存": 1,
                "聚水潭_编码": "SKU1",
            },
        }
    ]
    product = {
        "规格模版名称": "模版A",
        "上架属性": {"品牌": "哇爱"},
    }
    out = loader.ensure_product_specs(product, enable_code=False)
    assert out["规格参数名"] == ["规格"]
    assert "大号" in out["规格模板_list"]
    assert out["规格模板_list"]["大号"]["聚水潭_编码"] == "SKU1"


def test_ensure_specs_skips_when_already_present():
    loader = _loader()
    product = {
        "规格模版名称": "模版A",
        "规格模板_list": {"x": {"价格": 1}},
        "上架属性": {"a": 1},
    }
    out = loader.ensure_product_specs(product)
    assert out["规格模板_list"] == {"x": {"价格": 1}}
    loader.client.list_records.assert_not_called()


def test_ensure_attrs_requires_link():
    loader = _loader()
    with pytest.raises(FeishuLoadError, match="属性模版表"):
        loader.ensure_product_attrs({"属性模版名称": "x"})
