"""独立飞书流程。按店铺读取完整快照，使用数据库命名锁串行处理同一张表的读改写。"""

import hashlib  # 命名锁不能暴露飞书标识。
import json  # 对实际发送的字段做稳定序列化，用于核对同步内容。
import os  # 各工作表的配置来自业务环境。

from common.envload import load_envs
from common.runlog import get_logger
from common.taskhub.lease import ensure_lease
from .fields import _changes, _deliveries, _text, _key


def _write_key(table, shop, row):
    # 保留旧版摘要算法，切库时仍可核对曾经发送但未收到响应的请求。
    return hashlib.sha256(repr((table, shop, *_key(row["fields"]))).encode()).hexdigest()


def _reserve_creates(conn, cur, table, shop, part, *, unified=False):
    from common.db import quote_ident
    # 外部请求与 MySQL 不能在同一事务提交。先持久化唯一键，结果未知时宁可等待核对，
    # 也不因超时或飞书列表暂未可见而再次新增。正常重跑会先从飞书读到记录并转为比对更新。
    keys = [_write_key(table, shop, row) for row in part]
    marks = ",".join("%s" for _ in keys)
    legacy = "kwai_feishu_creates"
    if unified:
        # 同一 MySQL 实例可跨库操作。若有旧表，双写占位，回退旧版也能防重。
        original = os.getenv("MYSQL_DATABASE", "").strip()
        cur.execute("SELECT 1 FROM information_schema.tables WHERE table_schema=%s "
                    "AND table_name='kwai_feishu_creates'", (original,))
        legacy = f"{quote_ident(original)}.kwai_feishu_creates" if cur.fetchone() else None
        cur.execute("SELECT 1 FROM collect_sync_records WHERE target_type='feishu_video' "
                    f"AND target_key=%s AND business_key_hash IN ({marks})",
                    (table, *(bytes.fromhex(k) for k in keys)))
        if cur.fetchone():
            raise RuntimeError("飞书新增已有发送记录但列表未查到，请核对后处理")
    if legacy:
        cur.execute(f"SELECT write_key FROM {legacy} WHERE write_key IN ({marks})", tuple(keys))
        existing = cur.fetchone()
        if existing:
            raise RuntimeError(f"飞书新增已有发送记录但列表未查到，请核对后处理，写入编号 {existing['write_key']}")
        cur.executemany(f"INSERT INTO {legacy}(write_key) VALUES(%s)", [(key,) for key in keys])
    if unified:
        cur.executemany("INSERT INTO collect_sync_records(target_type,target_key,business_key_hash,status) "
                        "VALUES('feishu_video',%s,%s,'sending')", [(table, bytes.fromhex(k)) for k in keys])
    conn.commit()


def _record_sync(conn, cur, table, shop, part, results, payload, delivery):
    # 新增按业务键匹配响应，避免因飞书返回顺序变化而误绑记录。交付校验按目标行更新。
    ids = {_key(r["fields"]): r.get("record_id") for r in results if r.get("fields")}
    receipts = []
    for row in part:
        record_id = row.get("record_id") or ids.get(_key(row["fields"]))
        identity = hashlib.sha256(record_id.encode()).digest() if delivery else bytes.fromhex(_write_key(table, shop, row))
        body = json.dumps(row["fields"], ensure_ascii=False, sort_keys=True, allow_nan=False)
        receipts.append(("feishu_delivery" if delivery else "feishu_video", table, identity, record_id,
                         payload.get("batch_id"), payload.get("task_id"), hashlib.sha256(body.encode()).digest()))
    cur.executemany("INSERT INTO collect_sync_records(target_type,target_key,business_key_hash,target_record_id,"
                    "batch_id,task_id,data_hash,status,synced_at) VALUES(%s,%s,%s,%s,%s,%s,%s,'complete',NOW()) "
                    "ON DUPLICATE KEY UPDATE target_record_id=VALUES(target_record_id),batch_id=VALUES(batch_id),"
                    "task_id=VALUES(task_id),data_hash=VALUES(data_hash),status='complete',synced_at=NOW()", receipts)
    conn.commit()


def _confirm_visible(conn, cur, table, shop, records):
    # 若上次请求已送达但回执丢失，飞书列表可以证实记录已存在。只修复发送中的回执。
    cur.execute("SELECT business_key_hash FROM collect_sync_records WHERE target_type='feishu_video' "
                "AND target_key=%s AND status='sending'", (table,))
    pending = {r["business_key_hash"] for r in cur.fetchall()}
    if not pending:
        return
    confirmed = []
    for row in records:
        key = bytes.fromhex(_write_key(table, shop, row))
        if key in pending and row.get("record_id"):
            confirmed.append((row["record_id"], table, key))
    if confirmed:
        cur.executemany("UPDATE collect_sync_records SET status='complete',target_record_id=%s,synced_at=NOW() "
                        "WHERE target_type='feishu_video' AND target_key=%s AND business_key_hash=%s "
                        "AND status='sending'", confirmed)
        conn.commit()


def _sync(payload, delivery):
    from common.db import MysqlClient
    from kwaixiaodian.collect.repository import read_snapshots
    from common.feishu.bitable import BitableClient

    load_envs("apps/feishu_kwai")
    shop = payload.get("shop_key") or (payload.get("shop_info") or {}).get("shop_key")
    column = os.getenv("KWAI_SHOP_FIELD", "").strip()
    if not shop or (not column and shop != os.getenv("KWAI_SINGLE_SHOP_KEY")):
        raise ValueError("请指定快手店铺，并配置共表店铺字段或旧表唯一店铺编号")
    prefix = "KWAI_DELIVERY" if delivery else "KWAI_VIDEO"
    token, table = os.getenv(prefix + "_APP_TOKEN"), os.getenv(prefix + "_TABLE_ID")
    if not token or not table:
        raise ValueError(f"缺少 {prefix} 飞书表配置")
    api = BitableClient(app_id=os.environ["FEISHU_APP_ID"], app_secret=os.environ["FEISHU_APP_SECRET"])
    lock = "kwai:" + hashlib.sha256(table.encode()).hexdigest()[:48]
    log = get_logger("feishu_kwai_delivery_check" if delivery else "feishu_kwai_video_sync")
    database = os.getenv("MYSQL_COLLECTION_DATABASE", "").strip()
    db = MysqlClient(database=database) if database else MysqlClient()
    with db.connection() as (conn, cur):
        # GET_LOCK 随 MySQL 连接关闭释放，多台 Worker 同步同表时避免重复新增。
        cur.execute("SELECT GET_LOCK(%s,30) AS acquired", (lock,))
        if cur.fetchone()["acquired"] != 1:
            raise RuntimeError("飞书同步正在进行，请稍后重试")
        rows = read_snapshots(cur, shop, payload, delivery)
        log.info("步骤:读取快手快照 数量=%d", len(rows))
        records = api.list_records(token, table, page_size=500, max_pages=1000,
                                   filter='AND(CurrentValue.[平台]="快手",CurrentValue.[交付状态]="待交付")' if delivery else None)
        if len(records) >= 500000:
            raise RuntimeError("记录数达到分页上限，停止写入")
        if column:
            records = [r for r in records if _text(r["fields"].get(column)) == shop]
        if delivery:
            creates, updates = [], _deliveries(rows, records)
        else:
            creates, updates = _changes(rows, records)
            if column:
                for record in creates:
                    record["fields"][column] = shop
        dry = payload.get("dry_run", False)
        if not isinstance(dry, bool):
            raise ValueError("dry_run 必须为布尔值")
        if not dry:
            if database and not delivery:
                _confirm_visible(conn, cur, table, shop, records)
            for method, items in ((api.batch_create_records, creates), (api.batch_update_records, updates)):
                for i in range(0, len(items), 100):
                    part = items[i:i+100]
                    ensure_lease()
                    if items is creates:
                        _reserve_creates(conn, cur, table, shop, part, unified=bool(database))
                    result = method(token, table, part)
                    if len(result.get("records") or []) != len(part):
                        raise RuntimeError("飞书返回条数与请求不一致，请核对后重试")
                    if database:
                        _record_sync(conn, cur, table, shop, part, result["records"], payload, delivery)
        return {"ok": True, "shop_key": shop, "total": len(rows), "created": len(creates),
                "updated": len(updates), "dry_run": dry}
