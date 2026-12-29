# -*- coding: utf-8 -*-
"""把边界商品总览快照写入统一采集库。

本模块只增加业务侧适配，复用 ``taskhub_collection.repository.save_records``：
- 在 collect_schemas 幂等登记 v1；同版本若已有不同定义则报错，保留历史。
- 每轮新 batch_id，分片计划提前登记为 pending；同一 batch_id 可续跑。
- 每个分片单独事务：明细、分片回执、批次计数原子提交；失败回滚后仅记失败状态。
- 最后一片由公共仓储核对 actual_count == expected_count 后才把批次置 complete。
- 零行也是完整快照：登记一个空分片，让 collect_latest 能覆盖同日旧结果。
"""

# json：序列化 Schema 与不含凭据的批次筛选摘要。
import json
# os：读取统一采集库名 MYSQL_COLLECTION_DATABASE。
import os
# typing：类型标注与测试替身接口。
from typing import Any, Iterable
# uuid：每轮采集生成独立 32 位十六进制批次号。
import uuid

# 公共仓储是唯一写 collect_data 的入口；本业务层不复制它的 SQL 编码逻辑。
from taskhub_collection.repository import save_records
# 公共 MySQL 客户端读取当前应用的 .env 的 MYSQL_*；只连接已配置的统一采集库。
from taskhub_db import MysqlClient

from bianjie.collect.constants import DATA_TYPE, JOB_NAME, PLATFORM, SCHEMA_VERSION, SCOPE_KEY
from applications.bianjie_goods_overview.src.schema import schema_definition


def _positive_chunk_size(value: int) -> int:
    size = int(value)
    if size <= 0:
        raise ValueError("chunk_size 必须为正整数")
    return size


class CollectionStore:
    """边界 BI 商品总览的统一采集库适配器。"""

    def __init__(self, db: Any | None = None, *, database: str | None = None) -> None:
        if db is None:
            selected = (database or os.getenv("MYSQL_COLLECTION_DATABASE") or "").strip()
            if not selected:
                raise RuntimeError("缺少 MYSQL_COLLECTION_DATABASE，采集结果必须写入统一采集库")
            db = MysqlClient(database=selected)
        self.db = db

    def register_schema(self) -> None:
        """登记 v1 并读回核对，防止同版本号被悄悄改义。"""

        platform, data_type, version, description, schema = schema_definition()
        schema_text = json.dumps(
            schema,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        with self.db.connection() as (conn, cur):
            try:
                # 与参考仓储一致：已存在版本绝不覆盖；INSERT...SELECT 在 MySQL 对唯一键幂等。
                cur.execute(
                    "INSERT INTO collect_schemas(platform,data_type,schema_version,description,schema_json) "
                    "SELECT %s,%s,%s,%s,%s WHERE NOT EXISTS ("
                    "SELECT 1 FROM collect_schemas WHERE platform=%s AND data_type=%s AND schema_version=%s)",
                    (
                        platform,
                        data_type,
                        version,
                        description,
                        schema_text,
                        platform,
                        data_type,
                        version,
                    ),
                )
                cur.execute(
                    "SELECT schema_json FROM collect_schemas WHERE platform=%s AND data_type=%s AND schema_version=%s",
                    (platform, data_type, version),
                )
                row = cur.fetchone()
                if not row:
                    raise RuntimeError("采集 Schema 登记后未读到记录")
                stored = row["schema_json"]
                if isinstance(stored, (bytes, bytearray)):
                    stored = stored.decode("utf-8")
                if isinstance(stored, str):
                    stored = json.loads(stored)
                if stored != schema:
                    raise RuntimeError(
                        f"collect_schemas 已存在不同定义: {platform}/{data_type}/v{version}，请新增版本"
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def get_batch(self, batch_id: str) -> dict | None:
        """读取当前来源的批次摘要；调度重试据此识别已完成批次。"""

        with self.db.connection() as (_conn, cur):
            cur.execute(
                "SELECT batch_id,job_name,platform,data_type,scope_key,start_date,end_date,"
                "expected_count,actual_count,total_parts,success_parts,failed_parts,status,"
                "created_at,started_at,finished_at "
                "FROM collect_batches WHERE batch_id=%s",
                (batch_id,),
            )
            row = cur.fetchone()
        return dict(row) if row is not None else None

    def _mark_part_failed(self, batch_id: str, part_key: str, exc: BaseException) -> None:
        """记录失败分片并保留 running 状态，允许同 batch_id/part_key 重试。"""

        message = f"{type(exc).__name__}: {str(exc)[:300]}"
        with self.db.connection() as (conn, cur):
            try:
                cur.execute(
                    "UPDATE collect_parts SET status='failed',error_message=%s,"
                    "retry_count=COALESCE(retry_count,0)+1 "
                    "WHERE batch_id=%s AND part_key=%s AND status!='complete'",
                    (message, batch_id, part_key),
                )
                cur.execute(
                    "UPDATE collect_batches SET failed_parts=("
                    "SELECT COUNT(*) FROM collect_parts WHERE batch_id=%s AND status='failed') "
                    "WHERE batch_id=%s",
                    (batch_id, batch_id),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def save_snapshot(
        self,
        records: Iterable[tuple[Any, Any]],
        *,
        business_date: str,
        batch_id: str | None = None,
        chunk_size: int = 500,
        task_id: str | None = None,
        device_id: str | None = None,
        run_id: str | None = None,
        scope_key: str = SCOPE_KEY,
    ) -> dict:
        """保存一份完整快照；返回 batch_id、实际条数、分片数和是否复用旧批次。"""

        materialized = list(records)
        expected_count = len(materialized)
        chunk_size = _positive_chunk_size(chunk_size)
        day = str(business_date)
        if not day:
            raise ValueError("business_date 不能为空")
        self.register_schema()

        existing = None
        if batch_id is not None:
            batch_id = str(batch_id).strip()
            if len(batch_id) != 32 or any(ch not in "0123456789abcdef" for ch in batch_id.lower()):
                raise ValueError("batch_id 必须是32位十六进制字符串")
            existing = self.get_batch(batch_id)
            if existing is not None:
                checks = (
                    existing["job_name"] == JOB_NAME,
                    existing["platform"] == PLATFORM,
                    existing["data_type"] == DATA_TYPE,
                    existing["scope_key"] == scope_key,
                    str(existing["start_date"]) == day,
                    str(existing["end_date"]) == day,
                    int(existing["expected_count"]) == expected_count,
                )
                if not all(checks):
                    raise ValueError("重试批次与当前来源、范围、业务日期或预期条数不一致")
                if existing["status"] == "complete":
                    if int(existing["actual_count"]) != expected_count:
                        raise RuntimeError("已完成批次的实际条数与预期不一致")
                    # 已结束批次也走原有分片回执校验，避免同条数的不同数据被误认为成功。
                elif existing["status"] != "running":
                    raise ValueError(f"批次状态为 {existing['status']}，不能续跑")
        else:
            batch_id = uuid.uuid4().hex

        ranges = [(start, min(start + chunk_size, expected_count)) for start in range(0, expected_count, chunk_size)]
        if not ranges:
            # 零条也不会跳过计划：一个空分片使公共仓储将批次完整收口。
            ranges = [(0, 0)]
        total_parts = len(ranges)
        part_keys = [f"part-{index:05d}" for index in range(1, total_parts + 1)]

        if existing is None:
            params = json.dumps(
                {
                    "businessDate": day,
                    "daysType": 1,
                    "exportMode": 1,
                    "totalCount": expected_count,
                    "schemaVersion": SCHEMA_VERSION,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            with self.db.connection() as (conn, cur):
                try:
                    cur.execute(
                        "INSERT INTO collect_batches(batch_id,job_name,platform,data_type,scope_key,"
                        "shop_key,account_id,root_task_id,run_id,start_date,end_date,collect_mode,"
                        "params,expected_count,actual_count,total_parts,success_parts,failed_parts,status) "
                        "VALUES(%s,%s,%s,%s,%s,NULL,NULL,%s,%s,%s,%s,'snapshot',%s,%s,0,%s,0,0,'running')",
                        (
                            batch_id,
                            JOB_NAME,
                            PLATFORM,
                            DATA_TYPE,
                            scope_key,
                            task_id,
                            run_id,
                            day,
                            day,
                            params,
                            expected_count,
                            total_parts,
                        ),
                    )
                    cur.executemany(
                        "INSERT INTO collect_parts(batch_id,part_key,part_type,part_params,status) "
                        "VALUES(%s,%s,'object',%s,'pending')",
                        [
                            (batch_id, part_key, json.dumps({"start": start, "end": end}, separators=(",", ":")))
                            for part_key, (start, end) in zip(part_keys, ranges)
                        ],
                    )
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        else:
            expected_keys = set(part_keys)
            with self.db.connection() as (_conn, cur):
                cur.execute(
                    "SELECT part_key,part_params FROM collect_parts WHERE batch_id=%s",
                    (batch_id,),
                )
                actual_parts = {row["part_key"]: row["part_params"] for row in cur.fetchall()}
            if set(actual_parts) != expected_keys:
                raise ValueError("重试分片计划不一致，请保持相同 chunk_size 或新建批次")
            # 分片号不含行边界：例如 4 行按 2 行/片或 3 行/片都只有两个 part_key。
            # 因此必须逐片比对预登记的 [start,end)，不能只比 part_key 集合，否则重试会漏行。
            for part_key, (start, end) in zip(part_keys, ranges):
                raw_params = actual_parts[part_key]
                if isinstance(raw_params, (bytes, bytearray)):
                    raw_params = raw_params.decode("utf-8")
                if isinstance(raw_params, str):
                    raw_params = json.loads(raw_params)
                # 仓储回执由 save_records 独立核验，计划只比较原始分片边界。
                if isinstance(raw_params, dict):
                    raw_params.pop("_enling_receipt", None)
                if raw_params != {"start": start, "end": end}:
                    raise ValueError("重试分片范围不一致，请保持相同 chunk_size 或新建批次")

        for part_key, (start, end) in zip(part_keys, ranges):
            # 每个分片使用一个独立事务；网络与导出操作早已在事务外完成。
            try:
                with self.db.connection() as (conn, cur):
                    try:
                        save_records(
                            cur,
                            batch_id,
                            part_key,
                            materialized[start:end],
                            platform=PLATFORM,
                            data_type=DATA_TYPE,
                            scope_key=scope_key,
                            business_date=day,
                            task_id=task_id,
                            device_id=device_id,
                            run_id=run_id,
                            part_type="object",
                            schema_version=SCHEMA_VERSION,
                        )
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        raise
            except Exception as exc:
                # save_records 已原子回滚该片；事务外单独登记失败，随后停止后续分片。
                self._mark_part_failed(batch_id, part_key, exc)
                raise

        final = self.get_batch(batch_id)
        if (
            final is None
            or final["status"] != "complete"
            or int(final["actual_count"]) != expected_count
            or int(final["success_parts"]) != total_parts
            or int(final["failed_parts"]) != 0
        ):
            raise RuntimeError("采集批次尚未满足完整快照条件")
        return {
            "batch_id": batch_id,
            "count": expected_count,
            "total_parts": total_parts,
            "reused_complete": bool(existing and existing["status"] == "complete"),
        }
