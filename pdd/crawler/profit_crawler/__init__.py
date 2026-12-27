"""拼多多利润采集领域包：字段模型、采集器协议、编排与任务入口。"""

from .models import CollectionTask, ProfitRecord, validate_record

__all__ = ["CollectionTask", "ProfitRecord", "validate_record"]
