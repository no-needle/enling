"""拼多多利润采集编排。

这里只做范围路由与业务键去重；统一采集库写入由后续局部仓储适配器
调用 ``common.collection.repository.save_records``。当前不直接调用公共函数，
因为它要求 caller 已创建批次并传入 cursor，不能从裸记录列表推断。
"""

# typing：标准库类型标注；Iterable 描述可选的数据类型白名单。
from typing import Dict, Iterable, List

from .collectors import ProductCollector, ProfitCollector, StableCostCollector, WholeShopCollector
from .models import CollectionTask, ProfitRecord, validate_record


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
        重试、各自记录日志，所以这里在编排层按 data_type 过滤；未传白名单时
        保持原行为，不影响手工运行的 ``pdd_crawler``。
        """

        records: List[ProfitRecord] = []
        seen = set()
        allowed = set(data_types) if data_types is not None else None
        for scope in task.scopes:
            collector = self.collectors.get(scope)
            if collector is None:
                raise ValueError(f"未知采集范围: {scope}")
            for record in collector.collect(task):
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
