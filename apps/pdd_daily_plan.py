"""TaskHub 内置入口：拼多多每日采集计划（飞书配置 → 单元任务清单）。

导入时只注册轻量函数，业务实现留在 pdd/crawler/profit_crawler/daily_plan.py。
"""

from .registry import register

JOB_NAME = "pdd_daily_plan"


def run(payload):
    from pdd.crawler.profit_crawler.daily_plan import run_daily_plan

    return run_daily_plan(payload)


register(JOB_NAME, run)
