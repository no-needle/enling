"""按店铺保存每日快照。批次完成后一次对下游可见，旧数据只读保留。"""

import os  # 首页读取每页大小，后续页沿用同一值。
from datetime import date  # 还原首页固定的业务日期，跨午夜不重新计算。
import json  # MySQL JSON 保留数值与长字符串的类型。
import uuid  # 跨设备生成唯一批次号。
from pathlib import Path  # 通过模块路径定位随包发布的 SQL。

from common.collection.repository import read_latest, save_records
from common.db import MysqlClient
from common.taskhub.lease import ensure_lease
from .video import _days, _read_page


def _write_video(cur, batch, shop, day, number, rows, task_id):
    # 分片键包含日期，多个业务日都有第 1 页。账号只用于登录，业务范围按店铺隔离。
    save_records(cur, batch, f"{day}:{number}",
                 (([r["视频ID"], r["商品ID"]], r) for r in rows),
                 platform="kwaixiaodian", data_type="video", scope_key=shop, business_date=day,
                 task_id=task_id, schema_version=1, device_id=os.getenv("DEVICE_ID"), part_type="page" if number else "day")


def _plan_pages(cur, batch, items, days, total):
    # 先将所有合法页登记，避免子任务误传页码或数量让批次提前完成。
    if items:
        cur.executemany("INSERT INTO collect_parts(batch_id,part_key,part_type,part_params,status) "
                        "VALUES(%s,%s,'page',%s,'pending')",
                        [(batch, f"{i['day']}:{i['number']}", json.dumps(i)) for i in items])
    cur.execute("UPDATE collect_batches SET expected_count=%s,total_parts=%s WHERE batch_id=%s "
                "AND status='running' AND success_parts=%s AND actual_count<=%s",
                (total, len(days)+len(items), batch, len(days), total))
    if cur.rowcount != 1:
        raise ValueError("采集日期或条数不完整")
    if not items:
        cur.execute("UPDATE collect_batches SET status='complete',finished_at=NOW() WHERE batch_id=%s "
                    "AND actual_count=expected_count", (batch,))
        if cur.rowcount != 1:
            raise ValueError("实收条数与计划不一致")


def _save_page(payload, log):
    from .pipeline import _fetch
    page = payload["item"]
    batch, day, number = payload["batch_id"], date.fromisoformat(page["day"]), page["number"]
    info = payload["shop_info"]

    def read(client, current):
        return _read_page(client, current, number, page["size"], page["total"])[1]

    def recorded(cur):
        if database:
            cur.execute("SELECT p.status,p.part_params FROM collect_parts p JOIN collect_batches b "
                        "ON b.batch_id=p.batch_id WHERE p.batch_id=%s AND p.part_key=%s "
                        "AND b.platform='kwaixiaodian' AND b.data_type='video' AND b.scope_key=%s",
                        (batch, f"{day}:{number}", info["shop_key"]))
            planned = cur.fetchone()
            if not planned or json.loads(planned["part_params"] or "null") != page:
                raise ValueError("分页参数与采集计划不一致")
            return planned["status"] == "complete"
        cur.execute("SELECT 1 FROM kwai_collect_pages WHERE batch_id=%s AND business_date=%s AND page_no=%s",
                    (batch, day, number))
        return bool(cur.fetchone())

    database = os.getenv("MYSQL_COLLECTION_DATABASE", "").strip()
    db = MysqlClient(database=database or None)
    receipt = {"ok": True, "batch_id": batch, "shop_key": info["shop_key"], "page": number,
               "day": day.isoformat(), "total": min(page["size"], page["total"] - (number-1)*page["size"])}
    # 数据提交后若网关回报丢失，直接重放回执，无需依赖快手会话仍然有效。
    with db.connection() as (_, cur):
        if recorded(cur):
            return receipt
    if database:
        try:
            [(day, rows)] = _fetch(info, [day], log, reader=read, cached_only=True)
            ensure_lease()
            with db.connection() as (conn, cur):
                _write_video(cur, batch, info["shop_key"], day, number, rows, payload.get("task_id"))
                ensure_lease()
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
    database = os.getenv("MYSQL_COLLECTION_DATABASE", "").strip()
    db = MysqlClient(database=database or None)
    sql = Path(__file__).resolve().parents[1] / "sql/video.sql"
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
            total, rows = _read_page(client, day, 1, size)
            counts[day.isoformat()] = total
            return rows

        options["reader"] = first
    try:
        # 等待浏览器或网络时不占用数据库连接。失败批次不会替换前一次完整数据。
        for day, rows in _fetch(info, days, log, **options):
            ensure_lease()
            with db.connection() as (conn, cur):
                if database:
                    _write_video(cur, batch, info["shop_key"], day, 1 if paginate else 0, rows, task_id)
                else:
                    _insert_rows(cur, batch, day, rows)
                conn.commit()
            counts.setdefault(day.isoformat(), len(rows))
        total = sum(counts.values())
        items = [{"day": day, "number": number, "size": size, "total": count}
                 for day, count in counts.items() for number in range(2, (count + size - 1) // size + 1)] if paginate else []
        ensure_lease()
        with db.connection() as (conn, cur):
            if database:
                _plan_pages(cur, batch, items, days, total)
            elif items:
                cur.execute("UPDATE kwai_collect_batches SET total_count=%s WHERE batch_id=%s", (total, batch))
            else:
                cur.execute("UPDATE kwai_collect_batches SET status='complete',finished_at=NOW(),total_count=%s "
                            "WHERE batch_id=%s", (total, batch))
            ensure_lease()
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


def read_snapshots(cur, shop, payload, delivery):
    """按批次窗口、指定日期或全店历史读取各日最新有效快照。"""

    if os.getenv("MYSQL_COLLECTION_DATABASE", "").strip():
        window = {}
        if not delivery and payload.get("batch_id"):
            window["batch_id"] = payload["batch_id"]
        elif not delivery or payload.get("start_date") or payload.get("end_date"):
            days = _days(payload)
            window.update(start_date=days[0], end_date=days[-1])
        return read_latest(cur, platform="kwaixiaodian", data_type="video", scope_key=shop, **window)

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
