"""按店铺保存每日快照。批次完成后一次对下游可见，旧数据只读保留。"""

import os  # 首页读取每页大小，后续页沿用同一值。
from datetime import date  # 还原首页固定的业务日期，跨午夜不重新计算。
import json  # MySQL JSON 保留数值与长字符串的类型。
import uuid  # 跨设备生成唯一批次号。
from pathlib import Path  # 通过模块路径定位随包发布的 SQL。

from common.db import MysqlClient
from common.taskhub.lease import ensure_lease
from .video import _days, _read_page


def _save_page(payload, log):
    from .pipeline import _fetch
    page = payload["item"]
    batch, day, number = payload["batch_id"], date.fromisoformat(page["day"]), page["number"]
    info = payload["shop_info"]

    def read(client, current):
        return _read_page(client, current, number, page["size"], page["total"])[1]

    def recorded(cur):
        cur.execute("SELECT 1 FROM kwai_collect_pages WHERE batch_id=%s AND business_date=%s AND page_no=%s",
                    (batch, day, number))
        return bool(cur.fetchone())

    db = MysqlClient()
    receipt = {"ok": True, "batch_id": batch, "shop_key": info["shop_key"], "page": number,
               "day": day.isoformat(), "total": min(page["size"], page["total"] - (number-1)*page["size"])}
    # 数据提交后若网关回报丢失，直接重放回执，无需依赖快手会话仍然有效。
    with db.connection() as (_, cur):
        if recorded(cur):
            return receipt
    [(day, rows)] = _fetch(info, [day], log, reader=read, cached_only=True)
    ensure_lease()
    with db.connection() as (conn, cur):
        # 仅写入时锁批次行。并行 HTTP 请求不会持锁，重复租约也不会多记一页。
        cur.execute("SELECT status,total_count FROM kwai_collect_batches WHERE batch_id=%s AND shop_key=%s FOR UPDATE",
                    (batch, info["shop_key"]))
        state = cur.fetchone()
        if recorded(cur):
            return receipt
        if not state or state["status"] != "running":
            raise ValueError("采集批次不存在或已结束")
        _insert_rows(cur, batch, day, rows)
        cur.execute("INSERT INTO kwai_collect_pages VALUES(%s,%s,%s)", (batch, day, number))
        cur.execute("SELECT COUNT(*) AS n FROM kwai_collect_pages WHERE batch_id=%s", (batch,))
        if cur.fetchone()["n"] == payload["item_count"]:
            cur.execute("SELECT COUNT(*) AS n FROM kwai_video_snapshots WHERE batch_id=%s", (batch,))
            if cur.fetchone()["n"] != state["total_count"]:
                raise ValueError("分页汇总条数与首页不一致")
            cur.execute("UPDATE kwai_collect_batches SET status='complete',finished_at=NOW() WHERE batch_id=%s", (batch,))
        ensure_lease()
        conn.commit()
    return receipt


def _insert_rows(cur, batch, day, rows):
    # 快照主键拒绝不同页重复的视频与商品组合，避免去重后仍把残缺批次当作完成。
    if rows:
        cur.executemany("INSERT INTO kwai_video_snapshots(batch_id,business_date,video_id,item_id,fields_json) "
                        "VALUES(%s,%s,%s,%s,%s)",
                        [(batch, day, r["视频ID"], r["商品ID"], json.dumps(r, ensure_ascii=False)) for r in rows])


def save_batch(info, days, task_id, log, *, paginate=False):
    """按日落盘，写完全部日期才标记完成。"""
    from .pipeline import _fetch

    batch = uuid.uuid4().hex
    db = MysqlClient()
    sql = Path(__file__).resolve().parents[1] / "sql/video.sql"
    with db.connection() as (conn, cur):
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
            total, rows = _read_page(client, day, 1, size)
            counts[day.isoformat()] = total
            return rows

        options["reader"] = first
    try:
        # 等待浏览器或网络时不占用数据库连接。失败批次不会替换前一次完整数据。
        for day, rows in _fetch(info, days, log, **options):
            ensure_lease()
            with db.connection() as (conn, cur):
                _insert_rows(cur, batch, day, rows)
                conn.commit()
            counts.setdefault(day.isoformat(), len(rows))
        total = sum(counts.values())
        if paginate and any(n > size for n in counts.values()):
            ensure_lease()
            with db.connection() as (conn, cur):
                cur.execute("UPDATE kwai_collect_batches SET total_count=%s WHERE batch_id=%s", (total, batch))
                conn.commit()
            # 业务脚本决定如何拆分。网关只遍历对象数组，无需知道总数、日期和分页协议。
            items = [{"day": day, "number": number, "size": size, "total": count}
                     for day, count in counts.items() for number in range(2, (count + size - 1) // size + 1)]
            return {"ok": True, "batch_id": batch, "shop_key": info["shop_key"], "counts": counts,
                    "total": total, "items": items}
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
