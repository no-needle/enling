"""独立飞书流程。按店铺读取完整快照，使用数据库命名锁串行处理同一张表的读改写。"""

import hashlib  # 命名锁不能暴露飞书标识。
import os  # 各工作表的配置来自业务环境。

from common.envload import load_envs
from common.runlog import get_logger
from common.taskhub.lease import ensure_lease
from .fields import _changes, _deliveries, _text, _key


def _reserve_creates(conn, cur, table, shop, part):
    # 外部请求与 MySQL 不能在同一事务提交。先持久化唯一键，结果未知时宁可等待核对，
    # 也不因超时或飞书列表暂未可见而再次新增。正常重跑会先从飞书读到记录并转为比对更新。
    keys = [hashlib.sha256(repr((table, shop, *_key(row["fields"]))).encode()).hexdigest() for row in part]
    marks = ",".join("%s" for _ in keys)
    cur.execute(f"SELECT write_key FROM kwai_feishu_creates WHERE write_key IN ({marks})", tuple(keys))
    existing = cur.fetchone()
    if existing:
        raise RuntimeError(f"飞书新增已有发送记录但列表未查到，请核对后处理，写入编号 {existing['write_key']}")
    cur.executemany("INSERT INTO kwai_feishu_creates(write_key) VALUES(%s)", [(key,) for key in keys])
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
    with MysqlClient().connection() as (conn, cur):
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
            for method, items in ((api.batch_create_records, creates), (api.batch_update_records, updates)):
                for i in range(0, len(items), 100):
                    part = items[i:i+100]
                    ensure_lease()
                    if items is creates:
                        _reserve_creates(conn, cur, table, shop, part)
                    result = method(token, table, part)
                    if len(result.get("records") or []) != len(part):
                        raise RuntimeError("飞书返回条数与请求不一致，请核对后重试")
        return {"ok": True, "shop_key": shop, "total": len(rows), "created": len(creates),
                "updated": len(updates), "dry_run": dry}
