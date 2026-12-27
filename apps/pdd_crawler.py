# -*- coding: utf-8 -*-
"""拼多多利润采集任务入口。

这个模块放在统一 ``apps`` 包里，是因为 TaskHub Worker 只从 ``apps.registry``
按任务名查找并执行回调。真正的采集编排保存在 ``pdd/crawler`` 工作区，
这里做一层很薄的桥接，避免把采集业务代码搬出当前工作区。
"""

from __future__ import annotations

from typing import Any

from .registry import register

JOB_NAME = "pdd_crawler"


def run(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """TaskHub 回调：运行时才导入采集包，避免注册阶段加载重依赖。"""

    # 延迟导入：Worker 只需要注册表时，不加载 pdd 的浏览器、网络与数据库依赖。
    from pdd.crawler.profit_crawler.job import run_collection_job

    return run_collection_job(dict(payload or {}))


register(JOB_NAME, run)
