"""统一采集仓储。调用方持有事务，批次行锁串行化回执，网络请求放在事务外。"""

import hashlib  # SHA-256 把变长业务键压缩为固定长度索引。
import json  # 排序后序列化，避免对象字段顺序影响内容摘要。
from datetime import date  # 用来源业务日隔离同一对象的每日快照。


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def save_records(cur, batch_id, part_key, records, *, platform, data_type, scope_key,
                 business_date, task_id=None, device_id=None, run_id=None, part_type="object",
                 schema_version=1):
    """写一片 (业务键, JSON 数据) 序列，返回条数。调用方负责提交或在异常时回滚。"""
    day = date.fromisoformat(str(business_date))
    cur.execute("SELECT * FROM collect_batches WHERE batch_id=%s AND platform=%s AND data_type=%s "
                "AND scope_key=%s FOR UPDATE", (batch_id, platform, data_type, scope_key))
    batch = cur.fetchone()
    if not batch or not str(batch["start_date"]) <= day.isoformat() <= str(batch["end_date"]):
        raise ValueError("采集批次、来源或业务日期不匹配")
    cur.execute("SELECT id,status,record_count FROM collect_parts WHERE batch_id=%s AND part_key=%s FOR UPDATE",
                (batch_id, part_key))
    part = cur.fetchone()
    if part and part["status"] == "complete":
        return part["record_count"]
    if batch["status"] != "running":
        raise ValueError("采集批次已结束")
    if not part:
        if batch["total_parts"] is not None:
            raise ValueError("分片未在采集计划中登记")
        cur.execute("INSERT INTO collect_parts(batch_id,part_key,part_type,status) VALUES(%s,%s,%s,'running')",
                    (batch_id, part_key, part_type))
        part_id = cur.lastrowid
    else:
        part_id = part["id"]
    values = []
    for key, data in records:
        if key in (None, "", [], {}) or not isinstance(data, (dict, list)):
            raise ValueError("采集记录需要业务键，data 必须是 JSON 对象或数组")
        identity = _encode([platform, data_type, scope_key, day.isoformat(), key])
        body = _encode(data)
        values.append((platform, data_type, scope_key, batch["shop_key"], batch["account_id"], day,
                       _encode(key), hashlib.sha256(identity.encode()).digest(), batch_id, part_id,
                       task_id, body, hashlib.sha256(body.encode()).digest(), schema_version))
    if values:
        # 不忽略跨页重复键，否则缺页或翻页漂移会被误判为成功。
        cur.executemany("INSERT INTO collect_data(platform,data_type,scope_key,shop_key,account_id,"
                        "business_date,business_key,business_key_hash,batch_id,part_id,task_id,data,data_hash,"
                        "schema_version) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", values)
    cur.execute("UPDATE collect_parts SET status='complete',error_message=NULL,record_count=%s,task_id=%s,device_id=%s,"
                "run_id=%s,finished_at=NOW() WHERE id=%s", (len(values), task_id, device_id, run_id, part_id))
    cur.execute("UPDATE collect_batches SET actual_count=actual_count+%s,success_parts=success_parts+1 "
                ",failed_parts=failed_parts-%s WHERE batch_id=%s",
                (len(values), int(bool(part and part["status"] == "failed")), batch_id))
    if batch["total_parts"] is not None and batch["success_parts"] + 1 == batch["total_parts"]:
        if batch["actual_count"] + len(values) != batch["expected_count"]:
            raise ValueError("分片汇总条数与采集计划不一致")
        cur.execute("UPDATE collect_batches SET status='complete',finished_at=NOW() WHERE batch_id=%s", (batch_id,))
    return len(values)


def read_latest(cur, *, platform, data_type, scope_key, start_date=None, end_date=None, batch_id=None):
    """按来源和日期读取完整快照。旧批次只确定时间窗，重跑时仍使用每天最新有效数据。"""
    args = (platform, data_type, scope_key)
    scope = "platform=%s AND data_type=%s AND scope_key=%s"
    if batch_id:
        cur.execute("SELECT start_date,end_date FROM collect_batches WHERE " + scope +
                    " AND batch_id=%s AND status='complete' AND collect_mode='snapshot'", args + (batch_id,))
        batch = cur.fetchone()
        if not batch:
            raise ValueError("采集批次不存在、未完成或来源不一致")
        start_date, end_date = batch["start_date"], batch["end_date"]
    if (start_date is None) != (end_date is None):
        raise ValueError("请同时提供起止日期")
    if start_date is not None:
        scope += " AND business_date BETWEEN %s AND %s"
        args += (start_date, end_date)
    cur.execute("SELECT data FROM collect_latest WHERE " + scope, args)
    return [json.loads(row["data"]) for row in cur.fetchall()]
