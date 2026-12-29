# -*- coding: utf-8 -*-
"""拼多多利润采集任务入口。

本机与调度任务都由 SDK 传入 payload。只在调用时加载采集运行库，开发调试与 Worker 共用同一入口。
"""

from __future__ import annotations

# 直接执行模块会绕过版本选择和试跑检查，明确以非零退出码提示旧脚本迁移。
if __name__ == "__main__":
    raise SystemExit("请使用 python -m taskhub_sdk run 任务文件.json")

from typing import Any  # 标注调度消息中可变的业务字段。


JOB_NAME = "pdd_crawler"


def run(payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """恩零 回调：运行时才导入采集包，避免注册阶段加载重依赖。"""

    # 延迟导入：Worker 只需要注册表时，不加载 pdd 的浏览器、网络与数据库依赖。
    from domains.pdd_profit.job import run_collection_job

    return run_collection_job(dict(payload or {}))
