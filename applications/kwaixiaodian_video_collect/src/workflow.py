"""快手视频采集任务。首页登记批次与分页计划，分页任务只写自己被分配的分片。"""

import os  # 读取采集库及设备分页配置。
import uuid  # 每次首采使用独立批次，分片沿用原编号。

from domains.kwai_video import repository as repo


def save_batch(info, days, task_id, log, *, paginate=False):
    """按日落盘，写完全部日期才标记完成。"""
    from kwaixiaodian.collect.pipeline import _fetch

    batch = uuid.uuid4().hex
    database = os.getenv("MYSQL_COLLECTION_DATABASE", "").strip()
    db = repo.MysqlClient(database=database or None)
    sql = repo.VIDEO_SCHEMA
    with db.connection() as (conn, cur):
        if database:
            cur.execute("INSERT INTO collect_batches(batch_id,platform,data_type,scope_key,shop_key,"
                        "job_name,root_task_id,start_date,end_date) VALUES(%s,'kwaixiaodian','video',"
                        "%s,%s,'kwaixiaodian_video_collect',%s,%s,%s)",
                        (batch, info["shop_key"], info["shop_key"], task_id, days[0], days[-1]))
        else:
            # 允许管理员预建表后只给采集账号读写权限，正常运行不重复申请 DDL。
            cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE() "
                        "AND table_name IN ('kwai_collect_batches','kwai_video_snapshots','kwai_collect_pages','kwai_feishu_creates')")
            if cur.fetchone()["n"] != 4:
                for statement in sql.read_text(encoding="utf-8").split(";"):
                    if statement.strip():
                        cur.execute(statement)
            cur.execute("INSERT INTO kwai_collect_batches(batch_id,shop_key,task_id,start_date,end_date,status) "
                        "VALUES(%s,%s,%s,%s,%s,'running')",
                        (batch, info["shop_key"], task_id, days[0], days[-1]))
        conn.commit()
    counts = {}
    options = {}
    if paginate:
        size = max(1, min(100, int(os.getenv("KWAI_PAGE_SIZE", "100"))))

        def first(client, day):
            total, rows = repo.read_page(client, day, 1, size)
            counts[day.isoformat()] = total
            return rows

        options["reader"] = first
    try:
        # 等待浏览器或网络时不占用数据库连接。失败批次不会替换前一次完整数据。
        for day, rows in _fetch(info, days, log, **options):
            repo.ensure_lease()
            with db.connection() as (conn, cur):
                if database:
                    repo.write_video(cur, batch, info["shop_key"], day, 1 if paginate else 0, rows, task_id)
                else:
                    repo.insert_rows(cur, batch, day, rows)
                conn.commit()
            counts.setdefault(day.isoformat(), len(rows))
        total = sum(counts.values())
        items = [{"day": day, "number": number, "size": size, "total": count}
                 for day, count in counts.items() for number in range(2, (count + size - 1) // size + 1)] if paginate else []
        repo.ensure_lease()
        with db.connection() as (conn, cur):
            if database:
                repo.plan_pages(cur, batch, items, days, total)
            elif items:
                cur.execute("UPDATE kwai_collect_batches SET total_count=%s WHERE batch_id=%s", (total, batch))
            else:
                cur.execute("UPDATE kwai_collect_batches SET status='complete',finished_at=NOW(),total_count=%s "
                            "WHERE batch_id=%s", (total, batch))
            repo.ensure_lease()
            conn.commit()
        if items:
            return {"ok": True, "batch_id": batch, "shop_key": info["shop_key"], "counts": counts,
                    "total": total, "items": items}
    except Exception:
        with db.connection() as (conn, cur):
            table = "collect_batches" if database else "kwai_collect_batches"
            cur.execute(f"UPDATE {table} SET status='failed',finished_at=NOW() WHERE batch_id=%s "
                        "AND status='running'", (batch,))
            conn.commit()
        raise
    return {"ok": True, "batch_id": batch, "shop_key": info["shop_key"], "counts": counts, "total": total}
