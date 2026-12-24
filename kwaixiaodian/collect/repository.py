"""按店铺保存每日快照。批次完成后一次对下游可见，旧数据只读保留。"""

import json  # MySQL JSON 保留数值与长字符串的类型。
import uuid  # 跨设备生成唯一批次号。
from pathlib import Path  # 通过模块路径定位随包发布的 SQL。

from common.db import MysqlClient
from common.taskhub.lease import ensure_lease
from .video import _days


def save_batch(info, days, task_id, log):
    """按日落盘，写完全部日期才标记完成。"""
    from .pipeline import _fetch

    batch = uuid.uuid4().hex
    db = MysqlClient()
    sql = Path(__file__).resolve().parents[1] / "sql/video.sql"
    with db.connection() as (conn, cur):
        # 允许管理员预建表后只给采集账号读写权限，正常运行不重复申请 DDL。
        cur.execute("SELECT COUNT(*) AS n FROM information_schema.tables WHERE table_schema=DATABASE() "
                    "AND table_name IN ('kwai_collect_batches','kwai_video_snapshots')")
        if cur.fetchone()["n"] != 2:
            for statement in sql.read_text(encoding="utf-8").split(";"):
                if statement.strip():
                    cur.execute(statement)
        cur.execute("INSERT INTO kwai_collect_batches(batch_id,shop_key,task_id,start_date,end_date,status) "
                    "VALUES(%s,%s,%s,%s,%s,'running')",
                    (batch, info["shop_key"], task_id, days[0], days[-1]))
        conn.commit()
    counts = {}
    try:
        # 等待浏览器或网络时不占用数据库连接。失败批次不会替换前一次完整数据。
        for day, rows in _fetch(info, days, log):
            ensure_lease()
            with db.connection() as (conn, cur):
                if rows:
                    cur.executemany("INSERT INTO kwai_video_snapshots(batch_id,business_date,video_id,item_id,fields_json) "
                                    "VALUES(%s,%s,%s,%s,%s)",
                                    [(batch, day, r["视频ID"], r["商品ID"], json.dumps(r, ensure_ascii=False)) for r in rows])
                conn.commit()
            counts[day.isoformat()] = len(rows)
        total = sum(counts.values())
        ensure_lease()
        with db.connection() as (conn, cur):
            cur.execute("UPDATE kwai_collect_batches SET status='complete',finished_at=NOW(),total_count=%s "
                        "WHERE batch_id=%s", (total, batch))
            conn.commit()
    except Exception:
        with db.connection() as (conn, cur):
            cur.execute("UPDATE kwai_collect_batches SET status='failed',finished_at=NOW() WHERE batch_id=%s", (batch,))
            conn.commit()
        raise
    return {"ok": True, "batch_id": batch, "shop_key": info["shop_key"], "counts": counts, "total": total}


def read_snapshots(cur, shop, payload, delivery):
    """按批次窗口、指定日期或全店历史读取各日最新有效快照。"""

    # 全量核验可匹配更早发布的视频。视频同步只处理指定批次或日期。
    params = [shop]
    condition = ""
    if not delivery or payload.get("start_date") or payload.get("end_date"):
        if payload.get("batch_id") and not delivery:
            cur.execute("SELECT start_date,end_date FROM kwai_collect_batches "
                        "WHERE batch_id=%s AND shop_key=%s AND status='complete'", (payload["batch_id"], shop))
            batch = cur.fetchone()
            if not batch:
                raise ValueError("采集批次不存在、未完成或店铺不一致")
            begin, end = batch["start_date"], batch["end_date"]
        else:
            days = _days(payload)
            begin, end = days[0], days[-1]
        condition = " AND s.business_date BETWEEN %s AND %s"
        params.extend([begin, end])
    # 旧任务重试不能覆盖最近一次复核，包括新批次该日为零条的情形。
    cur.execute("""
        SELECT s.fields_json FROM kwai_video_snapshots s
        JOIN kwai_collect_batches b ON b.batch_id=s.batch_id
        WHERE b.shop_key=%s AND b.status='complete' """ + condition + """
        AND NOT EXISTS (SELECT 1 FROM kwai_collect_batches n WHERE n.shop_key=b.shop_key
          AND n.status='complete' AND n.seq>b.seq AND s.business_date BETWEEN n.start_date AND n.end_date)
    """, tuple(params))
    return [json.loads(r["fields_json"]) for r in cur.fetchall()]
