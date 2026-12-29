"""利润编排层的业务键去重测试。

本文件用轻量记录替身聚焦“去重粒度”，不访问网络、字体或数据库；
真实采集字段校验仍由采集器专项测试覆盖。
"""

# types：标准库，构造带有最小属性的记录替身。
from types import SimpleNamespace
# datetime：标准库，构造任务与记录的统计日期。
from datetime import date

# pytest：第三方测试框架，用于断言抛出的业务异常。
import pytest

from domains.pdd_profit import pipeline as pipeline_module
from pdd.crawler.profit_crawler.models import CollectionTask
from domains.pdd_profit.pipeline import ProfitPipeline
from pdd.crawler.profit_crawler.collectors import WholeShopCollector


class _FakeCollector:
    """固定返回一组记录，替代浏览器采集器以隔离去重逻辑。"""

    def __init__(self, records):
        self.records = records

    def collect(self, task):
        return self.records


def test_pipeline_default_page_sizes_match_operations_configuration():
    """默认编排向三类接口均发送各自上限：商品 50 条、稳定成本 50 条、全店托管 50 条。"""

    runner = ProfitPipeline()

    assert runner.collectors["product"].page_size == 50
    assert runner.collectors["stable_cost"].page_size == 50
    assert runner.collectors["whole_shop"].page_size == 50


def test_pipeline_keeps_same_goods_id_across_data_types(monkeypatch):
    """稳定成本与商品总成交可以有相同的 shop_id+goods_id，两类记录都应保留。"""

    monkeypatch.setattr(pipeline_module, "validate_record", lambda record: None)
    same_key = {"shop_id": "SHOP_001", "goods_id": "1046132329112"}
    stable = SimpleNamespace(
        data_type="stable_cost_detail", scope_key="SHOP_001", business_key=same_key
    )
    product = SimpleNamespace(
        data_type="product_summary", scope_key="SHOP_001", business_key=same_key
    )
    runner = ProfitPipeline(
        collectors={
            "stable_cost": _FakeCollector([stable]),
            "product": _FakeCollector([product]),
        }
    )

    # 本用例只验证两种数据的去重粒度；默认范围已含全店托管，因此这里显式限定已注入的采集器。
    records = runner.collect(
        CollectionTask("SHOP_001", date(2026, 12, 27), ["stable_cost", "product"])
    )

    assert [record.data_type for record in records] == ["stable_cost_detail", "product_summary"]


def test_pipeline_still_rejects_duplicate_business_key_within_same_type(monkeypatch):
    """同类型、同范围下重复业务键仍需报错，不能借跨类型粒度放宽数据质量检查。"""

    monkeypatch.setattr(pipeline_module, "validate_record", lambda record: None)
    key = {"shop_id": "SHOP_001", "goods_id": "1046132329112"}
    duplicate = SimpleNamespace(
        data_type="product_summary", scope_key="SHOP_001", business_key=key
    )
    runner = ProfitPipeline(collectors={"product": _FakeCollector([duplicate, duplicate])})

    with pytest.raises(ValueError, match="重复 business_key"):
        runner.collect(CollectionTask("SHOP_001", date(2026, 12, 27), ["product"]))


def test_pipeline_pushes_type_filter_and_skips_unrelated_collector():
    """单类型白名单只调用相关范围，并把全店托管类型下推给采集器。"""

    calls = []

    class _RecordingWholeShop(WholeShopCollector):
        def __init__(self):
            super().__init__(request=None)

        def collect(self, task, *, data_types=None):
            calls.append(("whole_shop", set(data_types) if data_types is not None else None))
            return []

    class _MustNotRunCollector:
        def collect(self, task):
            raise AssertionError("白名单未包含 stable_cost，不应调用该采集器")

    runner = ProfitPipeline(
        collectors={
            "stable_cost": _MustNotRunCollector(),
            "whole_shop": _RecordingWholeShop(),
        }
    )
    records = runner.collect(
        CollectionTask("SHOP_001", date(2026, 12, 27), ["stable_cost", "whole_shop"]),
        data_types=["whole_shop_summary"],
    )

    assert records == []
    assert calls == [("whole_shop", {"whole_shop_summary"})]
