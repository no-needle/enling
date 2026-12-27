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
from apps.feishu.prepare_product import JOB_NAME as PREPARE_PRODUCT_JOB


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
    if not store.get_app_by_job(conn, "feishu_query_records"):
        store.create_app(conn, job_name="feishu_query_records", display_name="飞书列表查询",
                         env_packages=["apps/feishu"], default_payload={"skip_empty": True})
    # 只登记请求触发的应用，启动时不创建任务，避免误发商品。
    if not store.get_app_by_job(conn, "feishu_link_split"):
        store.create_app(conn, job_name="feishu_link_split", display_name="飞书链接裂变",
                         default_payload={"record_id": ""}, max_concurrency=1)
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
    # 审核查询是正式上架链路的一环。关闭示例任务的生产库也要补登记，并保留管理员已有设置。
    if not store.get_app_by_job(conn, store.DOUDIAN_REVIEW_JOB):
        store.create_app(
            conn,
            job_name=store.DOUDIAN_REVIEW_JOB,
            display_name="抖店上架审核查询",
            description="复查已提交商品的审核状态，买家页可访问后再回写商品 ID 和链接。",
            env_packages=["doudian"],
        )
    # 天猫上架：已有部署补登记，与 prepare 一样幂等。
    if not store.get_app_by_job(conn, "tmall_publish"):
        store.create_app(
            conn,
            job_name="tmall_publish",
            display_name="天猫上架",
            description="天猫纯接口上架（apps.tmall_publish；默认正式上架并回写飞书）",
            env_packages=["tmall"],
            default_payload={
                "submit_mode": "formal",
                "use_probe_defaults": False,
                "update_feishu": True,
                "write_db": True,
                "ensure_login": True,
                "export_session": True,
                "record_id": "",
            },
            enabled=True,
        )
    if not store.get_app_by_job(conn, "pdd_publish"):
        store.create_app(
            conn,
            job_name="pdd_publish",
            display_name="拼多多上架",
            description="拼多多纯接口上架（apps.pdd_publish）",
            env_packages=["pdd"],
            default_payload={"record_id": ""},
            enabled=True,
        )
    catalog.ensure_default_catalog(conn)
    from .iam import ensure_default_iam

    ensure_default_iam(conn)
    conn.commit()

    flag = (os.getenv("TASKHUB_SEED") or ("1" if enable_examples else "0")).strip().lower()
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
