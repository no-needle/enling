# -*- coding: utf-8 -*-
"""首次启动写入示例应用与任务，方便打开管理页立刻有数据。

SQLite 默认生成示例任务，MySQL 默认只登记内置应用和权限。
"""

from __future__ import annotations

# os：TASKHUB_SEED。
import os

# sqlite3：标注原有 SQLite 入口；MySQL 实现相同的连接接口。
import sqlite3

from . import store
from taskhub_contracts.publishing import PRODUCT_NODES
from taskhub_contracts.collection_jobs import PLAN_JOBS


def maybe_seed(conn: sqlite3.Connection, *, enable_examples: bool = True) -> None:
    from . import catalog

    # 应用 / 设备 / 店铺目录始终保证示例底数（与是否 seed 任务无关）
    store.ensure_default_apps(conn)
    # 生产环境关闭示例数据时仍注册采集应用，不覆盖管理员调整过的并发和开关。
    for job, rule in store.COLLECTION_JOBS.items():
        if not store.get_app_by_job(conn, job):
            store.create_app(conn, job_name=job, display_name=rule["name"],
                             env_packages=[rule["env"]], max_concurrency=rule["limit"],
                             default_payload={flag: True for flag in rule.get("children", {})})
    # 只登记商品流程的入口，不创建实际任务。已有应用保留管理员配置。
    for job, options in PRODUCT_NODES.items():
        if not store.get_app_by_job(conn, job):
            store.create_app(conn, job_name=job, **options)
    store.scrub_doudian_publish_run_flags(conn)
    # 审核查询是正式上架链路的一环。关闭示例任务的生产库也要补登记，并保留管理员已有设置。
    for job, rule in store.REVIEW_FLOWS.items():
        if not store.get_app_by_job(conn, job):
            store.create_app(conn, job_name=job, display_name=rule["review_name"],
                             description="在原提交设备复查已提交的商品，不重新发布。",
                             env_packages=[rule["platform"]])
    # 首次部署才创建的示例由 ensure_default_apps 处理，避免恢复管理员已删除的应用。
    for job, rule in store.PUBLISH_FLOWS.items():
        if not rule.get("initial_only") and not store.get_app_by_job(conn, job):
            store.create_app(conn, job_name=job, display_name=rule["name"], description=rule["description"],
                             env_packages=[rule["platform"]], default_payload=rule["defaults"], enabled=True)
    for job, rule in PLAN_JOBS.items():
        if not store.get_app_by_job(conn, job):
            defaults = {"fanout": rule["fanout"]} if "fanout" in rule else {}
            store.create_app(conn, job_name=job, display_name=rule["name"], env_packages=[rule["env"]],
                             max_concurrency=rule["limit"], default_payload=defaults)
    catalog.ensure_default_catalog(conn)
    from .iam import ensure_default_iam

    ensure_default_iam(conn)
    conn.commit()

    flag = (os.getenv("TASKHUB_SEED") or ("1" if enable_examples else "0")).strip().lower()
    if flag in ("0", "false", "no", "off"):
        return
    n_disp = conn.execute("SELECT COUNT(*) AS n FROM dispatch_tasks").fetchone()["n"]
    if int(n_disp) > 0:
        return

    store.create_dispatch_task(
        conn,
        device_id="waai004",
        assign_device=True,
        job="doudian_publish",
        priority=10,
        schedule_type="immediate",
        env_packages=["doudian"],
        payload={
            "mode": "once",
            "task_params": {
                "链接编号": "SEED-DEMO-001",
                "销售渠道": "抖音",
                "销售店铺": "示例店铺",
                "shop": "示例店铺",
            },
        },
    )
    store.create_dispatch_task(
        conn,
        device_id="",
        assign_device=False,
        job="doudian_publish",
        priority=5,
        schedule_type="immediate",
        env_packages=["doudian"],
        payload={
            "mode": "once",
            "task_params": {
                "链接编号": "SEED-DEMO-002",
                "销售渠道": "抖音",
                "销售店铺": "示例店铺",
                "shop": "示例店铺",
            },
        },
    )
    conn.commit()
