"""统一采集仓储。调用方持有事务，批次行锁串行化回执，网络请求放在事务外。"""

import hashlib  # SHA-256 把变长业务键压缩为固定长度索引。
import json  # 排序后序列化，避免对象字段顺序影响内容摘要。
from datetime import date  # 用来源业务日隔离同一对象的每日快照。


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


_JSON_TYPES = {str: "string", bool: "boolean", int: "integer", float: "number",
               dict: "object", list: "array", type(None): "null"}


def _validate_fields(value, schema, path="$"):
    """检查仓库已登记的字段约束。只报告结构路径，避免把采集内容带进异常日志。"""
    # Python 的 bool 是 int 的子类，JSON 的布尔值必须与整数分开。
    actual = _JSON_TYPES.get(type(value))
    declared = schema.get("type")
    types = [declared] if isinstance(declared, str) else declared
    if types is not None and actual not in types and not (actual == "integer" and "number" in types):
        raise ValueError(f"采集字段 {path} 类型与 Schema 不匹配")
    if isinstance(value, str) and len(value) < schema.get("minLength", 0):
        raise ValueError(f"采集字段 {path} 长度不足")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                raise ValueError(f"采集缺少必填字段 {path}.{key}")
        for key, child in value.items():
            if key in properties:
                _validate_fields(child, properties[key], f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                raise ValueError(f"采集字段 {path} 包含未登记属性")
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, child in enumerate(value):
            _validate_fields(child, schema["items"], f"{path}[{index}]")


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
    # 在写入任何分片前核实来源登记，空分片也必须具备有效版本。
    cur.execute("SELECT schema_json FROM collect_schemas WHERE platform=%s AND data_type=%s AND schema_version=%s",
                (platform, data_type, schema_version))
    definition = cur.fetchone()
    if not definition:
        raise ValueError("采集来源未登记该 Schema 版本")
    schema = definition["schema_json"]
    if not isinstance(schema, dict):
        schema = json.loads(schema)
    cur.execute("SELECT id,status,record_count,part_params FROM collect_parts WHERE batch_id=%s AND part_key=%s FOR UPDATE",
                (batch_id, part_key))
    part = cur.fetchone()
    complete = part and part["status"] == "complete"
    if not complete and batch["status"] != "running":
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
        if schema.get("type") != ("object" if isinstance(data, dict) else "array"):
            raise ValueError("采集记录类型与登记的 Schema 不匹配")
        identity = _encode([platform, data_type, scope_key, day.isoformat(), key])
        body = _encode(data)
        values.append((platform, data_type, scope_key, batch["shop_key"], batch["account_id"], day,
                       _encode(key), hashlib.sha256(identity.encode()).digest(), batch_id, part_id,
                       task_id, body, hashlib.sha256(body.encode()).digest(), schema_version))
    # 复用 part_params 保存空分片也能核对的日期和版本，保留原采集计划。
    params = part["part_params"] if part else None
    if isinstance(params, (str, bytes)):
        params = json.loads(params)
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("分片参数必须是 JSON 对象")
    stamp = [day.isoformat(), schema_version]
    if complete:
        # 用已入库的键和内容摘要逐条核对，允许顺序变化，拒绝覆盖旧回执。
        cur.execute("SELECT business_key_hash,data_hash,schema_version FROM collect_data "
                    "WHERE batch_id=%s AND part_id=%s", (batch_id, part_id))
        existing = sorted((row["business_key_hash"], row["data_hash"], row["schema_version"])
                          for row in cur.fetchall())
        incoming = sorted((v[7], v[12], v[13]) for v in values)
        if (part["record_count"] != len(values) or incoming != existing
                or params.get("_enling_receipt", stamp if existing else None) != stamp):
            raise ValueError("分片重试与已完成回执不一致，或历史空分片缺少校验信息")
        return len(values)
    params["_enling_receipt"] = stamp
    cur.execute("UPDATE collect_parts SET part_params=%s WHERE id=%s", (_encode(params), part_id))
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
