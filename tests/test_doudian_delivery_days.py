"""抖店现货时效测试，仅构建本地表单，不提交商品。"""

# pytest 的参数化用例覆盖空配置和业务指定值。
import pytest

from applications.doudian_publish.src.policies import _stock_delivery_days
from doudian.publish.product import build_publish_model


@pytest.mark.parametrize("product, expected", [
    ({}, "2"),
    ({"delivery_delay_day": " ", "发货时效": None}, "2"),
    ({"发货时效": 1}, "1"),
    ({"delivery_delay_day": 3, "发货时效": 1}, "3"),
])
def test_stock_delivery_model(product, expected):
    model = build_publish_model(
        goods_category={}, title="测试", pic_urls=[], price=1, stock=1,
        freight_id="1", delivery_delay_day=_stock_delivery_days(product), wrap_values=True,
    )
    assert model["delivery_delay_day"]["value"] == expected
