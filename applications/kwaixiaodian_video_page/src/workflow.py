"""快手视频采集任务。首页登记批次与分页计划，分页任务只写自己被分配的分片。"""

import os  # 读取采集库及设备分页配置。
import json  # 核对数据库登记的分片参数。
from datetime import date  # 固定首页业务日期，避免跨午夜错日。

from domains.kwai_video import repository as repo


def _save_page(payload, log):
    from kwaixiaodian.collect.pipeline import _fetch
    page = payload["item"]
    batch, day, number = payload["batch_id"], date.fromisoformat(page["day"]), page["number"]
    info = payload["shop_info"]

    def read(client, current):
        return repo.read_page(client, current, number, page["size"], page["total"])[1]

    def recorded(cur):
        if database:
            cur.execute("SELECT p.status,p.part_params FROM collect_parts p JOIN collect_batches b "
                        "ON b.batch_id=p.batch_id WHERE p.batch_id=%s AND p.part_key=%s "
                        "AND b.platform='kwaixiaodian' AND b.data_type='video' AND b.scope_key=%s",
                        (batch, f"{day}:{number}", info["shop_key"]))
            planned = cur.fetchone()
            # 计划只核对页码、日期和取数范围，仓储生成的回执不属于任务参数。
            params = json.loads(planned["part_params"] or "null") if planned else None
            if isinstance(params, dict):
                params.pop("_enling_receipt", None)
            if not planned or params != page:
                raise ValueError("分页参数与采集计划不一致")
            return planned["status"] == "complete"
        cur.execute("SELECT 1 FROM kwai_collect_pages WHERE batch_id=%s AND business_date=%s AND page_no=%s",
                    (batch, day, number))
        return bool(cur.fetchone())

    database = os.getenv("MYSQL_COLLECTION_DATABASE", "").strip()
    db = repo.MysqlClient(database=database or None)
    receipt = {"ok": True, "batch_id": batch, "shop_key": info["shop_key"], "page": number,
               "day": day.isoformat(), "total": min(page["size"], page["total"] - (number-1)*page["size"])}
    # 数据提交后若网关回报丢失，直接重放回执，无需依赖快手会话仍然有效。
    with db.connection() as (_, cur):
        if recorded(cur):
            return receipt
    if database:
        try:
            [(day, rows)] = _fetch(info, [day], log, reader=read, cached_only=True)
            repo.ensure_lease()
            with db.connection() as (conn, cur):
                repo.write_video(cur, batch, info["shop_key"], day, number, rows, payload.get("task_id"))
                repo.ensure_lease()
                conn.commit()
        except Exception as exc:
            # 子任务可单独重试。失败分片保留在原计划，批次继续等待，不能覆盖并发成功回执。
            with db.connection() as (conn, cur):
                cur.execute("SELECT status FROM collect_batches WHERE batch_id=%s FOR UPDATE", (batch,))
                if cur.fetchone()["status"] == "running":
                    cur.execute("UPDATE collect_parts SET status='failed',error_message=%s,retry_count=retry_count+1 "
                                "WHERE batch_id=%s AND part_key=%s AND status!='complete'",
                                (type(exc).__name__, batch, f"{day}:{number}"))
                    cur.execute("UPDATE collect_batches SET failed_parts=(SELECT COUNT(*) FROM collect_parts "
                                "WHERE batch_id=%s AND status='failed') WHERE batch_id=%s", (batch, batch))
                    conn.commit()
            raise
        return receipt
    [(day, rows)] = _fetch(info, [day], log, reader=read, cached_only=True)
    repo.ensure_lease()
    with db.connection() as (conn, cur):
        # 仅写入时锁批次行。并行 HTTP 请求不会持锁，重复租约也不会多记一页。
        cur.execute("SELECT status,total_count FROM kwai_collect_batches WHERE batch_id=%s AND shop_key=%s FOR UPDATE",
                    (batch, info["shop_key"]))
        state = cur.fetchone()
        if recorded(cur):
            return receipt
        if not state or state["status"] != "running":
            raise ValueError("采集批次不存在或已结束")
        repo.insert_rows(cur, batch, day, rows)
        cur.execute("INSERT INTO kwai_collect_pages VALUES(%s,%s,%s)", (batch, day, number))
        cur.execute("SELECT COUNT(*) AS n FROM kwai_collect_pages WHERE batch_id=%s", (batch,))
        if cur.fetchone()["n"] == payload["item_count"]:
            cur.execute("SELECT COUNT(*) AS n FROM kwai_video_snapshots WHERE batch_id=%s", (batch,))
            if cur.fetchone()["n"] != state["total_count"]:
                raise ValueError("分页汇总条数与首页不一致")
            cur.execute("UPDATE kwai_collect_batches SET status='complete',finished_at=NOW() WHERE batch_id=%s", (batch,))
        repo.ensure_lease()
        conn.commit()
    return receipt
