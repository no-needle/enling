"""快手合作视频同步任务，独立运行时不需要浏览器或快手登录凭据。"""

from domains.kwai_sync.sync import sync_snapshot
from .src.rules import _changes

JOB_NAME = "feishu_kwai_video_sync"


def _plan(rows, records):
    """由应用确定写入集合，交付核验禁止新增订单。"""
    return _changes(rows, records)


def run(payload):
    return sync_snapshot(payload, job=JOB_NAME, prefix="KWAI_VIDEO",
                         delivery=False, record_filter=None, plan=_plan)
