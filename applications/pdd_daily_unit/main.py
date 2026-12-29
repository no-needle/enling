"""恩零 内置入口：拼多多每日采集单元（单店铺 × 单数据类型）。

恩零 fanout 把计划返回的每个 item 分别送入本任务；这里只做薄包装。
"""


JOB_NAME = "pdd_daily_unit"


def run(payload):
    from applications.pdd_daily_unit.src.workflow import run_daily_unit

    return run_daily_unit(payload)
