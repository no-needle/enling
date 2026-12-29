"""拼多多利润采集编排。

这里只做范围路由与业务键去重；统一采集库写入由后续局部仓储适配器
调用 ``taskhub_collection.repository.save_records``。当前不直接调用公共函数，
因为它要求 caller 已创建批次并传入 cursor，不能从裸记录列表推断。
"""

# typing：标准库类型标注；Iterable 描述可选的数据类型白名单。
from typing import Dict, Iterable, List

from pdd.crawler.profit_crawler.collectors import ProductCollector, ProfitCollector, StableCostCollector, WholeShopCollector
from pdd.crawler.profit_crawler.models import CollectionTask, ProfitRecord, validate_record


# 每个业务范围由哪些落库数据类型组成；单类型白名单与本表求交集后，
# 可以提前跳过完全不相干的范围，也能把全店托管拆成只跑汇总或只跑明细。
_SCOPE_DATA_TYPES = {
    "stable_cost": ("stable_cost_detail",),
    "whole_shop": ("whole_shop_summary", "whole_shop_detail"),
    "product": ("product_summary",),
}


class ProfitPipeline:
    """三类数据来源的最小编排器。"""

    def __init__(
        self,
        collectors: Dict[str, ProfitCollector] | None = None,
        *,
        client=None,
        product_endpoint: str | None = None,
    ) -> None:
        self.collectors = collectors or {
            "stable_cost": StableCostCollector(client=client),
            "whole_shop": WholeShopCollector(client=client),
            "product": ProductCollector(client=client, endpoint=product_endpoint),
        }

    def collect(
        self,
        task: CollectionTask,
        *,
        data_types: Iterable[str] | None = None,
    ) -> List[ProfitRecord]:
        """按范围采集并去重；每日单元可再传 ``data_types`` 只交付一个快照类型。

        ``whole_shop`` 一次采集会同时得到汇总和商品明细。日拆任务需要两者各自
        重试、各自记录日志，所以这里按 data_type 过滤。为避免日拆后仍重复请求，
        全店托管采集器支持单类型下推：明细单元不拉汇总接口，汇总单元有
        mall_id 时不再拉全量商品分页；其他范围未命中白名单时直接跳过采集器。
        未传白名单时保持原行为，不影响手工运行的 ``pdd_crawler``。
        """

        records: List[ProfitRecord] = []
        seen = set()
        allowed = set(data_types) if data_types is not None else None
        for scope in task.scopes:
            collector = self.collectors.get(scope)
            if collector is None:
                raise ValueError(f"未知采集范围: {scope}")
            scope_types = _SCOPE_DATA_TYPES.get(scope, ())
            selected_types = (
                {item for item in scope_types if item in allowed}
                if allowed is not None
                else set()
            )
            if allowed is not None and scope_types and not selected_types:
                # 本次白名单只关心其他范围的数据类型，不再浪费请求调用该采集器。
                continue
            if isinstance(collector, WholeShopCollector) and allowed is not None and selected_types:
                # 只有真实全店托管采集器接受下推参数；测试替身或外部自定义采集器
                # 仍按原 collect(task) 签名调用，保持向后兼容。
                collected = collector.collect(task, data_types=selected_types)
            else:
                collected = collector.collect(task)
            for record in collected:
                if allowed is not None and record.data_type not in allowed:
                    continue
                validate_record(record)
                # 不同数据类型可能有形状相同的业务键（稳定成本与商品总成交都用
                # shop_id + goods_id），去重必须带上 data_type 和 scope_key；
                # 否则同一商品同时出现在两类明细中会被误判为跨范围重复。
                key = (record.data_type, record.scope_key, repr(record.business_key))
                if key in seen:
                    raise ValueError(f"同批次出现重复 business_key: {record.business_key}")
                seen.add(key)
                records.append(record)
        return records
