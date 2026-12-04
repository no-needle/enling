# -*- coding: utf-8 -*-
"""首次启动写入示例应用与任务，方便打开管理页立刻有数据。

可用 ``TASKHUB_SEED=0`` 关闭示例任务；默认应用仍会 ``ensure_default_apps``。
"""

from __future__ import annotations

# os：TASKHUB_SEED。
import os

# sqlite3：
import sqlite3

from . import store
from apps.feishu.prepare_product import JOB_NAME as PREPARE_PRODUCT_JOB


def maybe_seed(conn: sqlite3.Connection) -> None:
    from . import catalog

    # 应用 / 设备 / 店铺目录始终保证示例底数（与是否 seed 任务无关）
    store.ensure_default_apps(conn)
    # 清掉历史默认里的 do_submit/force_republish，避免下游被默认为试跑。
    store.scrub_doudian_publish_run_flags(conn)
    # 内置准备任务由网关执行。按应用名补登记，已有部署也能在应用管理中看到。
    if not store.get_app_by_job(conn, PREPARE_PRODUCT_JOB):
        store.create_app(
            conn,
            job_name=PREPARE_PRODUCT_JOB,
            display_name="飞书商品数据准备",
            description="由 Scheduler 查询飞书并转换商品参数，可单独执行或配置下游。",
            default_payload={"platform": "doudian", "record_id": ""},
        )
    catalog.ensure_default_catalog(conn)
    from .iam import ensure_default_iam

    ensure_default_iam(conn)
    conn.commit()

    flag = (os.getenv("TASKHUB_SEED") or "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return
    n_prod = conn.execute("SELECT COUNT(*) AS n FROM product_tasks").fetchone()["n"]
    n_disp = conn.execute("SELECT COUNT(*) AS n FROM dispatch_tasks").fetchone()["n"]
    if int(n_prod) > 0 or int(n_disp) > 0:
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
    store.create_product_task(
        conn,
        channel="抖音",
        shop="示例店铺",
        link_no="SEED-PROD-001",
        record_id="recSEED001",
    )
    conn.commit()
