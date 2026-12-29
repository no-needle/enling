"""恩零 内置入口：拼多多每日采集计划（飞书配置 → 单元任务清单）。

导入时只注册轻量函数，业务实现留在 applications/pdd_daily_plan/src/workflow.py。
"""


JOB_NAME = "pdd_daily_plan"


def run(payload):
    from applications.pdd_daily_plan.src.workflow import run_daily_plan

    return run_daily_plan(payload)
