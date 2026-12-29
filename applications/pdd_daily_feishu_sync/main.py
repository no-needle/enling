"""同步任务独立注册，只读取完整快照，不执行平台采集。"""

from .src.workflow import JOB_NAME, run_daily_feishu_sync


def run(payload):
    return run_daily_feishu_sync(payload)
