# -*- coding: utf-8 -*-
"""把边界 BI 商品总览的完整快照同步到「BI利润」飞书表。

采集与同步分离：本模块只读统一采集库的 ``collect_latest``，不调用边界接口；
先用启用中的拼多多店铺配置匹配边界行，再读取这些店铺同一天最新完整的
``stable_cost_detail`` 快照汇总推广花费。飞书目标表按
``数据日期_店铺名称_商品ID`` 唯一；同步只替换目标表中的业务日期，保留历史。

账本复用公共 ``collect_sync_records``：写飞书前先认领 ``sending``，结果不确定记
``unknown``，成功记 ``synced``；重试先列真实表回查，不盲目新增。MySQL 用
``GET_LOCK`` 防止同一目标表、同一日期并发写。飞书批量单次上限按 200 条分块。
"""

from __future__ import annotations

import hashlib  # 用 SHA-256 生成账本业务键、目标内容和 MySQL 命名锁名称。
import json  # 解析采集库 JSON 文本，并生成与键顺序无关的目标内容哈希。
import os  # 读取统一库名及飞书应用凭据；不打印任何秘密。
import uuid  # 独立执行且未带任务编号时生成追踪编号。
from dataclasses import dataclass  # 用不可变数据类描述一条待写行及其摘要。
from datetime import date, datetime, timedelta, timezone  # 校验业务日并按北京时间转换实际采集时间。
from decimal import Decimal, InvalidOperation  # 金额先按十进制计算，避免浮点累加误差。
from typing import Any, Mapping, Optional  # 提供类型标注与只读映射接口。

from taskhub_feishu.bitable import BitableClient  # 复用公共飞书鉴权、分页和批量方法。
from taskhub_core.runlog import get_logger  # 仅写任务号、批次和数量，不写 Cookie/令牌。

from taskhub_gateway.lease import ensure_lease  # 写入前确认设备仍持有任务。
from taskhub_feishu._fields import date_to_ms, is_enabled, plain_text  # 复用已验证的飞书日期、启用状态和多选文本解析。

JOB_NAME = "bianjie_bi_profit_sync"
LEDGER_TYPE = "bianjie_goods_overview_bi_profit"
SOURCE_NAME = "边界BI"
ACTIVE = ("synced", "sending", "unknown", "deleting")


class SyncError(RuntimeError):
    """可以转换成任务失败回执的、不会泄露凭据的同步错误。"""

    def __init__(self, code: str, message: Any) -> None:
        super().__init__(str(message))
        self.code = code


@dataclass(frozen=True)
class DesiredRow:
    """一条待写飞书记录及其可重复计算的幂等标识。"""

    key: str
    key_hash: bytes
    data_hash: bytes
    fields: dict[str, Any]


class BiProfitSync:
    """一次替换目标飞书表中一个业务日期的边界商品行。"""

    def __init__(
        self,
        *,
        db: Any,
        client: Any,
        app_token: str,
        config_table_id: str,
        target_table_id: str,
        batch_size: int = 200,
        allow_delete: bool = False,
    ) -> None:
        self.db = db
        self.allow_delete = allow_delete
        self.client = client
        self.app_token = app_token
        self.config_table_id = config_table_id
        self.target_table_id = target_table_id
        self.batch_size = max(1, min(int(batch_size), 500))

    def run(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """返回结构化回执；调度器据 ``ok`` 判断是否需要重试同一批次。"""

        try:
            return self._run(payload)
        except SyncError as exc:
            return self._failed(exc.code, exc)
        except Exception as exc:  # noqa: BLE001 - 外部连接/响应异常统一收敛为回执
            return self._failed("sync_failed", type(exc).__name__)

    def _failed(self, code: str, error: Any) -> dict[str, Any]:
        text = str(error).encode("utf-8")[:500].decode("utf-8", errors="ignore")
        get_logger(JOB_NAME).error("步骤:BI利润同步失败 code=%s detail=%s", code, text)
        return {"ok": False, "job": JOB_NAME, "status": "failed", "error_code": code, "error": text}

    def _run(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise SyncError("invalid_payload", "同步入参必须是 JSON 对象")
        raw_day = str(payload.get("business_date") or payload.get("run_date") or "").strip()
        try:
            # 与采集入口相同：未显式给日期时取北京时间昨日，绝不使用 UTC 日期。
            day = raw_day or (datetime.now(timezone(timedelta(hours=8))).date() - timedelta(days=1)).isoformat()
            parsed = date.fromisoformat(day)
        except (TypeError, ValueError) as exc:
            raise SyncError("invalid_payload", "business_date 必须为 YYYY-MM-DD") from exc
        if parsed.isoformat() != day:
            raise SyncError("invalid_payload", "business_date 必须为 YYYY-MM-DD")
        task_id = str(payload.get("task_id") or payload.get("_task_id") or payload.get("run_id") or uuid.uuid4().hex)
        run_token = ("bianjie_bi_sync:" + task_id)[:128]
        with self.db.connection() as (conn, cur):
            lock = "bjbi_" + hashlib.sha256(f"{self.target_table_id}:{day}".encode("utf-8")).hexdigest()[:48]
            acquired = False
            try:
                cur.execute("SELECT GET_LOCK(%s, 0) AS acquired", (lock,))
                lock_row = cur.fetchone()
                # 两种驱动的行对象都支持下标访问；不走 dict.get 以兼容 sqlite3.Row。
                acquired = bool(lock_row[0]) if lock_row is not None else False
                if not acquired:
                    raise SyncError("sync_in_progress", "同一BI利润目标表与日期已有同步在运行")
                return self._sync(conn, cur, day, run_token)
            finally:
                if acquired:
                    try:
                        cur.execute("SELECT RELEASE_LOCK(%s)", (lock,))
                    except Exception:  # noqa: BLE001 - 不覆盖主错误
                        get_logger(JOB_NAME).warning("步骤:释放BI利润同步锁失败")

    def _sync(self, conn: Any, cur: Any, day: str, run_token: str) -> dict[str, Any]:
        # 1. 只读最新完整边界批次；进行中、失败或旧的批次不参与同步。
        cur.execute(
            "SELECT batch_id,root_task_id,run_id,actual_count,finished_at,started_at,created_at FROM collect_batches "
            "WHERE platform=%s AND data_type=%s AND scope_key=%s AND collect_mode='snapshot' "
            "AND status='complete' AND start_date=%s AND end_date=%s ORDER BY id DESC LIMIT 1",
            ("bianjie", "goods_overview", self._scope(), day, day),
        )
        batch = cur.fetchone()
        if not batch:
            raise SyncError("missing_snapshot", f"没有覆盖 {day} 的完整边界商品总览批次")
        # MySQL DictCursor 与测试用 sqlite3.Row 都支持按键取值；转普通字典以兼容 get。
        batch = dict(batch)
        batch_id = str(batch["batch_id"])
        cur.execute(
            "SELECT id,batch_id,task_id,data,data_hash,collected_at FROM collect_latest "
            "WHERE platform=%s AND data_type=%s AND scope_key=%s AND business_date=%s AND batch_id=%s ORDER BY id",
            ("bianjie", "goods_overview", self._scope(), day, batch_id),
        )
        rows = list(cur.fetchall())
        if len(rows) != int(batch["actual_count"] or 0):
            raise SyncError("snapshot_inconsistent", "边界商品总览快照条数与完整批次不一致")
        raw_time = batch.get("finished_at") or batch.get("started_at") or batch.get("created_at")
        if isinstance(raw_time, datetime):
            parsed_time = raw_time
        elif isinstance(raw_time, str) and raw_time.strip():
            parsed_time = datetime.fromisoformat(raw_time.strip().replace("Z", "+00:00"))
        else:
            raise SyncError("invalid_snapshot", "完整边界批次缺少实际采集时间")
        if parsed_time.tzinfo is None:
            parsed_time = parsed_time.replace(tzinfo=timezone(timedelta(hours=8)))
        collected_ms = int(parsed_time.timestamp() * 1000)

        # 2. 拼多多稳定成本先完整读取与校验，再开始任何飞书写操作。
        stable_costs, pdd_ids = self._stable_costs(cur, day)
        desired = self._desired_rows(rows, day, collected_ms, str(batch.get("root_task_id") or batch.get("run_id") or run_token), stable_costs, pdd_ids)

        # 3. 整表列表：公式键跨渠道也可能冲突，必须先发现全部问题再写第一条。
        items = self.client.list_records(self.app_token, self.target_table_id, page_size=100, max_pages=None)
        existing: dict[str, dict[str, Any]] = {}
        placeholders: list[tuple[str, str]] = []
        for record in items:
            if not isinstance(record, Mapping):
                raise SyncError("target_invalid_row", "飞书返回了非对象记录")
            rid = str(record.get("record_id") or record.get("id") or "")
            fields = record.get("fields") or {}
            if not rid or not isinstance(fields, Mapping):
                raise SyncError("target_invalid_row", "飞书记录缺少编号或字段对象")
            key = plain_text(fields.get("唯一键")).strip()
            if not key:
                raise SyncError("target_invalid_row", "目标表存在缺少唯一键的非占位行")
            if key == "__" and not fields.get("数据日期") and not fields.get("商品ID"):
                placeholders.append((key, rid))
                continue
            if key in existing:
                raise SyncError("target_duplicate", "目标表存在重复公式唯一键")
            existing[key] = {"record_id": rid, "fields": fields}

        cur.execute(
            "SELECT id,target_record_id,status,data_hash,business_key_hash,task_id FROM collect_sync_records "
            "WHERE target_type=%s AND target_key=%s",
            (LEDGER_TYPE, self.target_table_id),
        )
        ledger: dict[bytes, dict[str, Any]] = {}
        for entry in cur.fetchall():
            entry = dict(entry)
            raw_hash = entry["business_key_hash"]
            key_hash = bytes.fromhex(raw_hash) if isinstance(raw_hash, str) else bytes(raw_hash)
            raw_data_hash = entry.get("data_hash")
            data_hash = (bytes.fromhex(raw_data_hash) if isinstance(raw_data_hash, str) else bytes(raw_data_hash)) if raw_data_hash else None
            ledger[key_hash] = {
                "id": int(entry["id"]), "target_record_id": entry.get("target_record_id") or None,
                "status": entry.get("status"), "data_hash": data_hash,
            }

        by_key = {row.key: row for row in desired}
        target_ms = date_to_ms(day)
        stale: list[tuple[str, str, dict[str, Any] | None]] = []
        for key, record in existing.items():
            fields = record["fields"]
            try:
                row_ms = int(fields.get("数据日期") or 0)
            except (TypeError, ValueError) as exc:
                raise SyncError("target_invalid_row", f"目标行数据日期非法: {record['record_id']}") from exc
            if key in by_key:
                if row_ms != target_ms or plain_text(fields.get("店铺名称")) != plain_text(by_key[key].fields["店铺名称"]):
                    raise SyncError("target_conflict", f"目标公式键与待写日期或店铺冲突: {record['record_id']}")
                expected_id = by_key[key].fields["店铺ID"]
                if plain_text(fields.get("店铺ID")) != expected_id:
                    raise SyncError("target_conflict", f"目标公式键对应了其它店铺ID: {record['record_id']}")
            elif row_ms == target_ms:
                entry = ledger.get(hashlib.sha256(key.encode("utf-8")).digest())
                if not entry or entry["status"] not in ACTIVE or entry.get("target_record_id") != record["record_id"]:
                    raise SyncError("unmanaged_target_row", f"目标日期存在非本任务管理的行: {record['record_id']}")
                stale.append((key, record["record_id"], entry))
        for _key, rid in placeholders:
            stale.append(("__placeholder__", rid, None))

        # 未获企业显式授权时，在首次改表前停止，避免产生半份替换结果。
        if stale and not self.allow_delete:
            raise SyncError("delete_disabled", "目标日期存在待清理旧行，请核对企业同步配置")
        counters = {"created": 0, "updated": 0, "unchanged": 0, "deleted": 0, "empty": not desired}
        creates: list[tuple[DesiredRow, str]] = []
        updates: list[tuple[DesiredRow, str]] = []
        for item in desired:
            rec = existing.get(item.key)
            rid = rec["record_id"] if rec else None
            entry = ledger.get(item.key_hash)
            if (
                rid and entry and entry["status"] == "synced"
                and entry.get("target_record_id") == rid and entry.get("data_hash") == item.data_hash
            ):
                counters["unchanged"] += 1
                continue
            self._claim(conn, cur, item, rid, run_token, batch_id)
            if rid:
                updates.append((item, rid))
            else:
                creates.append((item, ""))
            ledger[item.key_hash] = {"id": entry["id"] if entry else None, "target_record_id": rid, "status": "sending", "data_hash": item.data_hash}

        # 4. 更新已有行；批量调用按固定上限分片。写前先认领，异常记 unknown。
        for start in range(0, len(updates), self.batch_size):
            chunk = updates[start : start + self.batch_size]
            try:
                ensure_lease()
                self.client.batch_update_records(
                    self.app_token, self.target_table_id,
                    [{"record_id": rid, "fields": item.fields} for item, rid in chunk],
                )
            except Exception as exc:  # noqa: BLE001
                for item, _rid in chunk:
                    self._mark(conn, cur, item.key_hash, "unknown", type(exc).__name__)
                raise SyncError("feishu_write_unknown", f"BI利润批量更新结果未知: {type(exc).__name__}") from exc
            for item, _rid in chunk:
                self._mark(conn, cur, item.key_hash, "synced", None)
                counters["updated"] += 1

        # 5. 新增行：飞书批量返回按输入顺序给出 record_id；缺少编号按未知处理并回查。
        for start in range(0, len(creates), self.batch_size):
            chunk = creates[start : start + self.batch_size]
            try:
                ensure_lease()
                result = self.client.batch_create_records(
                    self.app_token, self.target_table_id, [{"fields": item.fields} for item, _rid in chunk],
                )
                created = result.get("records") if isinstance(result, Mapping) else None
                ids = [str((r or {}).get("record_id") or "") for r in (created or [])]
                if len(ids) != len(chunk) or not all(ids):
                    raise RuntimeError("飞书批量新增回执条数或record_id缺失")
            except Exception as exc:  # noqa: BLE001
                for item, _rid in chunk:
                    self._mark(conn, cur, item.key_hash, "unknown", type(exc).__name__)
                raise SyncError("feishu_write_unknown", f"BI利润批量新增结果未知: {type(exc).__name__}") from exc
            for (item, _rid), rid in zip(chunk, ids):
                self._mark(conn, cur, item.key_hash, "synced", None, rid)
                ledger[item.key_hash]["target_record_id"] = rid
                existing[item.key] = {"record_id": rid, "fields": item.fields}
                counters["created"] += 1

        # 6. 删除同日期旧行和明确的空占位。其他管理项必须先确认是本任务账本中的行。
        for start in range(0, len(stale), self.batch_size):
            chunk = stale[start : start + self.batch_size]
            for _key, rid, entry in chunk:
                if entry:
                    self._deleting(conn, cur, entry["id"], run_token)
            try:
                ensure_lease()
                self.client.batch_delete_records(self.app_token, self.target_table_id, [rid for _key, rid, _entry in chunk])
            except Exception as exc:  # noqa: BLE001
                for _key, _rid, entry in chunk:
                    if entry:
                        self._mark(conn, cur, entry["id"], "unknown", type(exc).__name__, by_id=True)
                raise SyncError("feishu_delete_unknown", f"BI利润批量删除结果未知: {type(exc).__name__}") from exc
            for _key, rid, entry in chunk:
                if entry:
                    self._mark(conn, cur, entry["id"], "deleted", None, None, by_id=True)
                for key, record in list(existing.items()):
                    if record["record_id"] == rid:
                        existing.pop(key, None)
                counters["deleted"] += 1

        # 7. 回执丢失但服务端最终没有该行，或已被外部删除：把残留活动账本收敛为 deleted。
        live = {record["record_id"] for record in existing.values()} | {rid for _key, rid in placeholders if rid in {r.get("record_id") for r in items}}
        # placeholders 已在上一步删除；没有账本的占位行不会进入 live。
        for key_hash, entry in ledger.items():
            rid = entry.get("target_record_id")
            if entry["status"] in ACTIVE and (not rid or rid not in live):
                self._mark(conn, cur, key_hash, "deleted", None, None)
                entry["status"] = "deleted"
                entry["target_record_id"] = None
        conn.commit()
        result = {"ok": True, "job": JOB_NAME, "status": "ok", "business_date": day, "source_batch_id": batch_id,
                  "rows": len(desired), "target_table_id": self.target_table_id, **counters}
        get_logger(JOB_NAME).info("步骤:BI利润飞书同步完成 date=%s batch=%s result=%s", day, batch_id, counters)
        return result

    @staticmethod
    def _scope() -> str:
        from bianjie.collect.constants import SCOPE_KEY
        return SCOPE_KEY

    def _stable_costs(self, cur: Any, day: str) -> tuple[dict[str, dict[str, Decimal]], dict[str, str]]:
        """解析配置表并读取当天完整拼多多稳定成本；返回(店铺名→{商品ID→花费}, 名称→店铺ID)。"""
        configs = self.client.list_records(self.app_token, self.config_table_id, page_size=100, max_pages=None)
        if not isinstance(configs, list):
            raise SyncError("invalid_config", "店铺采集配置表返回格式错误")
        enabled: dict[str, dict[str, Any]] = {}
        known_names: dict[str, str] = {}
        for row in configs:
            if not isinstance(row, Mapping) or not isinstance(row.get("fields"), Mapping):
                continue
            fields = row["fields"]
            sid = plain_text(fields.get("店铺ID")).strip()
            name = plain_text(fields.get("店铺名称")).strip()
            if not sid or not name:
                continue
            known_names.setdefault(name, sid)
            # 与 pdd_daily_plan 同口径：同一店铺只采用第一条启用配置行。
            if sid not in enabled and is_enabled(fields.get("是否启用")):
                scopes = self._scopes(fields.get("采集范围"))
                enabled[sid] = {"name": name, "scopes": scopes}

        costs: dict[str, dict[str, Decimal]] = {}
        ids_by_name: dict[str, list[str]] = {}
        for row in configs:
            if isinstance(row, Mapping) and isinstance(row.get("fields"), Mapping):
                name = plain_text(row["fields"].get("店铺名称")).strip()
                sid = plain_text(row["fields"].get("店铺ID")).strip()
                if name and sid and sid not in ids_by_name.get(name, []):
                    ids_by_name.setdefault(name, []).append(sid)
        for name, ids in ids_by_name.items():
            # 飞书公式只按名称定位；同名多店必须阻断，不能任选其中一家套成本。
            if len(ids) > 1:
                raise SyncError("pdd_shop_ambiguous", f"拼多多配置中存在同名多店: {name}")
            ids_by_name[name] = ids

        # 全部启用且包含稳定成本推广的店铺都必须有当天完整快照，否则不能写入 0。
        for sid, info in enabled.items():
            if "稳定成本推广" not in info["scopes"]:
                continue
            value = self._shop_cost(cur, sid, day)
            if value is None:
                raise SyncError("missing_pdd_snapshot", f"拼多多店铺 {sid} 缺少 {day} 的完整稳定成本快照")
            costs[info["name"]] = value
        # 停用店铺不强制要求快照；若当天仍有完整历史批次，按真实值使用，否则为 0。
        for name, ids in ids_by_name.items():
            if name in costs:
                continue
            sid = ids[0]
            if sid in enabled and "稳定成本推广" in enabled[sid]["scopes"]:
                continue
            optional = self._shop_cost(cur, sid, day)
            costs[name] = optional if optional is not None else {}
        # 上游目标表字段是文本，调用方只需要唯一店铺ID，不把列表编码进飞书。
        return costs, {name: ids[0] for name, ids in ids_by_name.items()}

    @staticmethod
    def _scopes(raw: Any) -> set[str]:
        if isinstance(raw, str):
            return {part.strip() for part in raw.replace("，", ",").split(",") if part.strip()}
        if isinstance(raw, Mapping):
            return {plain_text(raw.get("text") or raw.get("name") or raw.get("value")).strip()}
        if isinstance(raw, (list, tuple, set)):
            result: set[str] = set()
            for item in raw:
                text = plain_text(item.get("text") or item.get("name") or item.get("value")) if isinstance(item, Mapping) else plain_text(item)
                if text.strip():
                    result.add(text.strip())
            return result
        return set()

    @staticmethod
    def _shop_cost(cur: Any, sid: str, day: str) -> dict[str, Decimal] | None:
        cur.execute(
            "SELECT batch_id,actual_count FROM collect_batches WHERE platform=%s AND data_type=%s "
            "AND scope_key=%s AND collect_mode='snapshot' AND status='complete' "
            "AND start_date<=%s AND end_date>=%s ORDER BY id DESC LIMIT 1",
            ("pdd", "stable_cost_detail", sid, day, day),
        )
        batch = cur.fetchone()
        if not batch:
            return None
        batch_id = str(batch["batch_id"])
        cur.execute(
            "SELECT data FROM collect_latest WHERE platform=%s AND data_type=%s AND scope_key=%s "
            "AND business_date=%s AND batch_id=%s ORDER BY id",
            ("pdd", "stable_cost_detail", sid, day, batch_id),
        )
        rows = list(cur.fetchall())
        if len(rows) != int(batch["actual_count"] or 0):
            raise SyncError("pdd_snapshot_inconsistent", f"拼多多店铺 {sid} 稳定成本快照条数不一致")
        by_goods: dict[str, Decimal] = {}
        for row in rows:
            raw = row["data"]
            data = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
            if not isinstance(data, Mapping) or not str(data.get("goods_id") or "").strip():
                raise SyncError("invalid_pdd_snapshot", f"拼多多店铺 {sid} 存在缺少商品ID的快照")
            goods_id = str(data["goods_id"]).strip()
            by_goods[goods_id] = by_goods.get(goods_id, Decimal("0")) + _decimal(data.get("spend"), "拼多多推广花费")
        return by_goods

    def _desired_rows(
        self, rows: list[Any], day: str, collected_ms: int, task_id: str,
        stable_costs: dict[str, dict[str, Decimal]], ids_by_name: dict[str, str],
    ) -> list[DesiredRow]:
        desired: list[DesiredRow] = []
        seen: set[str] = set()
        for row in rows:
            raw = row["data"]
            data = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
            if not isinstance(data, Mapping) or not isinstance(data.get("fields"), Mapping):
                raise SyncError("invalid_snapshot", "边界商品总览快照 data 不是合法对象")
            shop = str(data.get("shop") or "").strip()
            product_id = str(data.get("product_id") or "").strip()
            product_name = str(data.get("product_name") or "").strip()
            channel = str(data.get("channel") or "").strip()
            if not shop or not product_id:
                raise SyncError("invalid_snapshot", "边界商品行缺少店铺名称或商品ID")
            key = f"{day}_{shop}_{product_id}"
            if key in seen:
                raise SyncError("duplicate_logical_key", f"目标公式唯一键重复（含跨渠道同名同商品）: {key}")
            seen.add(key)
            fields = data["fields"]
            try:
                bi_profit = _number(fields["T_利润(支付预估)"], "BI利润")
                bi_spend = _number(fields["R_推广花费(支付预估)"], "BI推广花费")
            except KeyError as exc:
                raise SyncError("invalid_snapshot", f"边界导出缺少利润/推广花费字段: {exc}") from exc
            is_pdd = channel.lower() in {"pdd", "拼多多"}
            if is_pdd:
                if shop not in ids_by_name:
                    raise SyncError("unknown_pdd_shop", f"边界快照中的拼多多店铺不在采集配置中: {shop}")
                shop_id = ids_by_name[shop]
                stable = stable_costs.get(shop, {}).get(product_id, Decimal("0"))
            else:
                # 边界导出不含平台数字店铺ID；用渠道+店铺名称作为稳定的展示/追踪标识。
                shop_id = f"{channel}:{shop}"
                stable = Decimal("0")
            target_fields = {
                "数据日期": date_to_ms(day),
                "店铺ID": shop_id,
                "店铺名称": shop,
                "商品ID": product_id,
                "商品名称": product_name,
                "BI利润": bi_profit,
                "BI推广花费": bi_spend,
                "稳定成本推广花费": _number(stable, "稳定成本推广花费"),
                "数据来源": SOURCE_NAME,
                "任务ID": task_id[:128],
                "采集时间": collected_ms,
            }
            key_hash = hashlib.sha256(key.encode("utf-8")).digest()
            canonical = json.dumps(target_fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            desired.append(DesiredRow(key, key_hash, hashlib.sha256(canonical.encode("utf-8")).digest(), target_fields))
        return desired

    def _claim(self, conn: Any, cur: Any, item: DesiredRow, rid: Optional[str], run_token: str, batch_id: str) -> None:
        """先登记发送占位再调用外部接口；UPDATE 后按 rowcount 决定 INSERT 可同时跑于 SQLite。"""
        cur.execute(
            "UPDATE collect_sync_records SET data_hash=%s,target_record_id=%s,task_id=%s,status='sending',"
            "error_message=NULL,retry_count=retry_count+1,synced_at=NULL,batch_id=%s "
            "WHERE target_type=%s AND target_key=%s AND business_key_hash=%s",
            (item.data_hash, rid, run_token, batch_id, LEDGER_TYPE, self.target_table_id, item.key_hash),
        )
        if cur.rowcount == 0:
            cur.execute(
                "INSERT INTO collect_sync_records (batch_id,target_type,target_key,business_key_hash,data_hash,"
                "target_record_id,task_id,status,error_message,retry_count) VALUES (%s,%s,%s,%s,%s,%s,%s,'sending',NULL,0)",
                (batch_id, LEDGER_TYPE, self.target_table_id, item.key_hash, item.data_hash, rid, run_token),
            )
        conn.commit()

    def _mark(self, conn: Any, cur: Any, key_hash: bytes | int, status: str, error: Optional[str],
              rid: Optional[str] = None, *, by_id: bool = False) -> None:
        if by_id:
            cur.execute(
                "UPDATE collect_sync_records SET status=%s,error_message=%s,synced_at=CASE WHEN %s='synced' THEN CURRENT_TIMESTAMP ELSE synced_at END "
                "WHERE id=%s",
                (status, error, status, key_hash),
            )
        else:
            cur.execute(
                "UPDATE collect_sync_records SET status=%s,error_message=%s,"
                "target_record_id=CASE WHEN %s IS NOT NULL THEN %s ELSE target_record_id END,"
                "synced_at=CASE WHEN %s='synced' THEN CURRENT_TIMESTAMP ELSE synced_at END "
                "WHERE target_type=%s AND target_key=%s AND business_key_hash=%s",
                (status, error, rid, rid, status, LEDGER_TYPE, self.target_table_id, key_hash),
            )
        conn.commit()

    def _deleting(self, conn: Any, cur: Any, ledger_id: int, run_token: str) -> None:
        cur.execute(
            "UPDATE collect_sync_records SET status='deleting',task_id=%s,error_message=NULL,retry_count=retry_count+1 WHERE id=%s",
            (run_token, ledger_id),
        )
        conn.commit()


def _decimal(value: Any, field: str) -> Decimal:
    if value is None or value == "" or isinstance(value, bool):
        raise ValueError(f"{field} 不是有效数值")
    text = str(value).strip().replace(",", "")
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} 不是有效数值: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"{field} 不是有限数值")
    return number


def _number(value: Any, field: str) -> int | float:
    number = _decimal(value, field)
    return int(number) if number == number.to_integral_value() else float(number)


def _default_sync(db: Any) -> BiProfitSync:
    app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
    app_secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
    if not app_id or not app_secret:
        raise SyncError("config_error", "缺少 FEISHU_APP_ID / FEISHU_APP_SECRET")
    # 目标只能由部署方指定，不允许调度参数覆盖企业配置。
    token, config, target = (os.getenv("BIANJIE_PROFIT_" + name, "").strip()
                             for name in ("APP_TOKEN", "CONFIG_TABLE", "TARGET_TABLE"))
    if not all((token, config, target)) or config == target:
        raise SyncError("config_error", "请配置 BI 利润应用及不同的配置表、目标表")
    return BiProfitSync(db=db, client=BitableClient(app_id=app_id, app_secret=app_secret),
                        app_token=token, config_table_id=config, target_table_id=target,
                        allow_delete=os.getenv("BIANJIE_PROFIT_ALLOW_DELETE") == "1")


def sync_bi_profit(payload: Mapping[str, Any], *, sync: Optional[BiProfitSync] = None, db: Any = None) -> dict[str, Any]:
    """调度/采集后调用入口；优先使用注入实例或连接，避免测试访问真实外部服务。"""
    try:
        if sync is None:
            if db is None:
                database = (os.getenv("MYSQL_COLLECTION_DATABASE") or "").strip()
                if not database:
                    raise SyncError("config_error", "缺少 MYSQL_COLLECTION_DATABASE")
                from taskhub_db import MysqlClient
                db = MysqlClient(database=database)
            sync = _default_sync(db)
        return sync.run(payload)
    except SyncError as exc:
        return {"ok": False, "job": JOB_NAME, "status": "failed", "error_code": exc.code, "error": type(exc).__name__}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "job": JOB_NAME, "status": "failed", "error_code": "sync_failed", "error": type(exc).__name__}
