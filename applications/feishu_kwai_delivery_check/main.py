"""快手发样交付核验任务，独立运行时不需要浏览器或快手登录凭据。"""

from domains.kwai_sync.sync import sync_snapshot
from .src.rules import _deliveries

JOB_NAME = "feishu_kwai_delivery_check"


def _plan(rows, records):
    """由应用确定写入集合，交付核验禁止新增订单。"""
    return [], _deliveries(rows, records)


def run(payload):
    return sync_snapshot(payload, job=JOB_NAME, prefix="KWAI_DELIVERY",
                         delivery=True, record_filter='AND(CurrentValue.[平台]="快手",CurrentValue.[交付状态]="待交付")', plan=_plan)
