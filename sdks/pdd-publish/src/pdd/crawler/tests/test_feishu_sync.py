"""拼多多每日飞书同步：使用内存采集库与模拟 Bitable，不访问真实飞书或生产数据。"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from applications.pdd_daily_feishu_sync.src import workflow as sync_mod
from domains.pdd_profit.daily_status import DEFAULT_APP_TOKEN, date_to_ms
from applications.pdd_daily_feishu_sync.src.workflow import (
    FeishuDailySync,
    desired_row,
    run_daily_feishu_sync,
)

DAY = "2026-12-27"
SHOP = "900001"
NAME = "测试店"
STABLE = "stable_cost_detail"
SUMMARY = "whole_shop_summary"
W_DETAIL = "whole_shop_detail"
PRODUCT = "product_summary"
NOW = 1798416000000


def sha(value: Any) -> bytes:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).digest()


def ad_data(goods: str = "1001", spend: str = "10.50", *, shop: str = SHOP) -> dict[str, Any]:
    return {
        "shop_id": shop,
        "goods_id": goods,
        "goods_name": "测试商品" + goods,
        "ad_id": "ad-" + goods,
        "plan_id": "p-1",
        "ad_group_id": "g-1",
        "ad_group_name": "核心分组",
        "promotion_status": "推广中",
        "daily_budget": "300.00",
        "target_roi": "2.5",
        "spend": spend,
        "net_gmv": "105.25",
        "actual_roi": "4.12",
        "net_orders": 3,
        "metrics": {
            "impression": "1,200", "click": 36, "ctr": "3.00%", "orderNum": "4",
            "cvr": "11.11%", "marketingSpend": "2.50", "gmv": "120.00",
        },
        "raw": {"ignored": "不需要写入飞书"},
    }


def summary_data(*, plan_status: str | None = None) -> dict[str, Any]:
    raw_plan: dict[str, Any] = {"merchantAccountStatus": 3, "originMaxCost": "300"}
    if plan_status is not None:
        raw_plan["planStatusDesc"] = plan_status
    return {
        "shop_id": SHOP, "mall_id": "m-1", "plan_id": "plan-1",
        "daily_budget": "300.00", "target_roi": 2.5, "spend": "10.50",
        "net_gmv": "105.25", "actual_roi": "4.12", "net_orders": 3,
        "metrics": {"impression": 1000, "click": 50, "ctr": "5.00%", "orderNum": 3,
                    "cvr": "6.00%", "gmv": "120.00", "marketingSpend": "1.00"},
        "raw_plan": raw_plan,
    }


def product_data(*, visitors: str = "1,234") -> dict[str, Any]:
    return {
        "shop_id": SHOP, "goods_id": "2001", "goods_name": "商品汇总",
        "stat_date": DAY, "new_goods_visitors": visitors, "conversion_rate": "12.35%",
        "goods_pv": "8,888", "decoded_fields": {"payOrdrUsrCnt": "1,024", "payOrdrCnt": "8", "goodsPv": "8,888"},
        "raw": {"obfuscated": "original"},
    }


class FakeCursor:
    """实现同步 SQL 所需的最小语义；同时保留每次执行，便于断言先占位后外写。"""

    def __init__(self, db: "FakeDB") -> None:
        self.db = db
        self.rows: list[dict[str, Any]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.db.sql.append(" ".join(sql.split()))
        if "GET_LOCK" in sql:
            self.rows = [{"acquired": 1}]
        elif "RELEASE_LOCK" in sql:
            self.rows = []
        elif "FROM collect_batches" in sql:
            data_type, scope, day = params[1], params[2], params[3]
            batch = self.db.latest_batch(data_type, scope, day)
            self.rows = [{"batch_id": batch["batch_id"]}] if batch else []
        elif "FROM collect_latest" in sql:
            data_type, scope, day = params[1], params[2], params[3]
            batch = self.db.latest_batch(data_type, scope, day)
            rows = [copy.deepcopy(r) for r in self.db.data if batch and r["batch_id"] == batch["batch_id"]
                    and r["data_type"] == data_type and r["scope_key"] == scope and r["business_date"] == day]
            # 真实 PyMySQL 对 collect_latest.data（MySQL JSON 列）返回 JSON 文本而非 dict；
            # FakeDB 内部可存对象，但交给被测 SQL 路径的行必须模拟真实驱动的返回形态。
            for row in rows:
                row["data"] = json.dumps(row["data"], ensure_ascii=False, separators=(",", ":"))
            self.rows = rows
        elif "FROM collect_sync_records s" in sql:
            data_type, table_id, _, _, scope, day = params
            result = []
            for entry in self.db.ledger.values():
                if entry["target_type"] != data_type or entry["target_key"] != table_id:
                    continue
                related = [d for d in self.db.data if d["business_key_hash"] == entry["business_key_hash"]
                           and d["platform"] == "pdd" and d["data_type"] == data_type
                           and d["scope_key"] == scope and d["business_date"] == day]
                if not related:
                    continue
                sent = next((d["data"] for d in self.db.data if d["business_key_hash"] == entry["business_key_hash"]
                             and d["batch_id"] == entry["batch_id"]), None)
                # 账本回查的 sent_data 同样由真实 SQL 返回 JSON 文本，不能只在测试里给对象。
                wire_sent = json.dumps(sent, ensure_ascii=False, separators=(",", ":")) if isinstance(sent, dict) else sent
                result.append({**entry, "ledger_id": entry["id"], "sent_data": wire_sent})
            self.rows = result
        elif sql.startswith("INSERT INTO collect_sync_records"):
            data_id, batch_id, dtype, table, key_hash, data_hash, rid, task = params
            unique = (dtype, table, key_hash)
            old = self.db.ledger.get(unique)
            # 对齐真实 ON DUPLICATE KEY UPDATE：认领新批次时覆盖来源批次、数据主键和内容哈希；
            # target_record_id 沿用外部回查处拿到的原飞书行，不回退为 None。
            entry = old if old is not None else {"id": self.db.next_id()}
            entry.update({
                "data_id": data_id, "batch_id": batch_id,
                "target_type": dtype, "target_key": table, "business_key_hash": key_hash, "data_hash": data_hash,
                "target_record_id": rid, "task_id": task, "status": "sending", "error_message": None,
                "retry_count": (old["retry_count"] + 1) if old else 0,
            })
            self.db.ledger[unique] = entry
        elif "SET status='synced'" in sql:
            rid, dtype, table, key_hash = params
            e = self.db.ledger[(dtype, table, key_hash)]
            e.update(status="synced", target_record_id=rid, error_message=None)
        elif "SET status='unknown',error_message=%s WHERE target_type" in sql:
            error, dtype, table, key_hash = params
            self.db.ledger[(dtype, table, key_hash)].update(status="unknown", error_message=error)
        elif "SET status='deleting'" in sql:
            task, ledger_id = params
            e = self.db.by_id(ledger_id)
            e.update(status="deleting", task_id=task, error_message=None, retry_count=e["retry_count"] + 1)
        elif "SET status='unknown',error_message=%s WHERE id" in sql:
            error, ledger_id = params
            self.db.by_id(ledger_id).update(status="unknown", error_message=error)
        elif "SET status='deleted'" in sql:
            (ledger_id,) = params
            self.db.by_id(ledger_id).update(status="deleted", target_record_id=None, error_message=None)
        else:
            raise AssertionError("未模拟的 SQL: " + sql)

    def fetchone(self) -> Any:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self.rows)


class FakeDB:
    def __init__(self) -> None:
        self.batches: list[dict[str, Any]] = []
        self.data: list[dict[str, Any]] = []
        self.ledger: dict[tuple[str, str, bytes], dict[str, Any]] = {}
        self.sql: list[str] = []
        self.id = 0
        self.batch_seq = 0
        self.cur = FakeCursor(self)
        self.conn = self

    def next_id(self) -> int:
        self.id += 1
        return self.id

    def connection(self):
        db = self

        class Ctx:
            def __enter__(self):
                return db.conn, db.cur

            def __exit__(self, *args):
                return False

        return Ctx()

    def commit(self) -> None:
        pass

    def by_id(self, ledger_id: int) -> dict[str, Any]:
        return next(e for e in self.ledger.values() if e["id"] == ledger_id)

    def add_snapshot(self, data_type: str, data: list[dict[str, Any]], *, day: str = DAY, scope: str = SHOP,
                     batch_id: str | None = None, status: str = "complete", mode: str = "snapshot",
                     collected_at: datetime | None = None) -> str:
        self.batch_seq += 1
        batch_id = batch_id or f"b{self.batch_seq}"
        # 每个真实批次都有独立的采集完成时刻；默认顺序递增模拟次日重新采集。
        actual_collected_at = collected_at or (
            datetime(2026, 12, 28, 8, 0, tzinfo=timezone(timedelta(hours=8)))
            + timedelta(minutes=5 * (self.batch_seq - 1))
        )
        self.batches.append({"seq": self.batch_seq, "batch_id": batch_id, "platform": "pdd", "data_type": data_type,
                             "scope_key": scope, "start_date": day, "end_date": day, "collect_mode": mode, "status": status})
        for raw in data:
            data_id = self.next_id()
            item = copy.deepcopy(raw)
            item.update(
                id=data_id, batch_id=batch_id, platform="pdd", data_type=data_type, scope_key=scope, business_date=day,
                task_id=raw.get("task_id", "collect-task-1"), data_hash=sha(raw["data"]),
                business_key={"shop_id": scope, "goods_id": raw["data"].get("goods_id", "whole_shop")},
                collected_at=actual_collected_at,
            )
            # 同一业务键在多次批次中保持一致摘要，模拟真实仓储按业务键而非批次哈希。
            item["business_key_hash"] = sha(item["business_key"])
            self.data.append(item)
        return batch_id

    def latest_batch(self, data_type: str, scope: str, day: str) -> dict[str, Any] | None:
        found = [b for b in self.batches if b["platform"] == "pdd" and b["data_type"] == data_type
                 and b["scope_key"] == scope and b["start_date"] <= day <= b["end_date"]
                 and b["collect_mode"] == "snapshot" and b["status"] == "complete"]
        return max(found, key=lambda b: b["seq"]) if found else None


class FakeBitable:
    def __init__(self) -> None:
        self.tables = {tid: [] for tid in sync_mod.TABLE_IDS.values()}
        self.config = [{"record_id": "cfg-1", "fields": {"店铺ID": SHOP, "店铺名称": NAME}}]
        self.calls: list[tuple[str, str]] = []
        self.rec = 0
        self.hooks: dict[str, list[str]] = {}

    def _hook(self, op: str) -> str | None:
        queue = self.hooks.get(op) or []
        return queue.pop(0) if queue else None

    def _with_formula(self, table_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        out = copy.deepcopy(fields)
        day = next((d for d in ("2026-12-26", DAY, "2026-12-28") if date_to_ms(d) == fields["数据日期"]), "")
        key = day + "_" + str(fields["店铺名称"])
        if table_id != sync_mod.TABLE_IDS[SUMMARY]:
            key += "_" + str(fields["商品ID"])
        out["唯一键"] = key
        return out

    def list_records(self, app_token: str, table_id: str, **kwargs: Any) -> list[dict[str, Any]]:
        assert app_token == DEFAULT_APP_TOKEN and kwargs.get("max_pages") is None
        self.calls.append(("list", table_id))
        rows = self.config if table_id == sync_mod.DEFAULT_CONFIG_TABLE_ID else self.tables[table_id]
        if self._hook("list_after") == "fail":
            raise TimeoutError("list timeout")
        return copy.deepcopy(rows)

    def create_record(self, app_token: str, table_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("create", table_id))
        mode = self._hook("create")
        if mode == "before":
            raise TimeoutError("create request rejected by transport")
        self.rec += 1
        rid = f"rec-{self.rec}"
        self.tables[table_id].append({"record_id": rid, "fields": self._with_formula(table_id, fields)})
        if mode == "after":
            raise TimeoutError("create response lost")
        return {"record": {"record_id": rid}}

    def update_record(self, app_token: str, table_id: str, record_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("update", table_id))
        mode = self._hook("update")
        if mode == "before":
            raise TimeoutError("update request rejected by transport")
        rec = next(r for r in self.tables[table_id] if r["record_id"] == record_id)
        rec["fields"] = self._with_formula(table_id, fields)
        if mode == "after":
            raise TimeoutError("update response lost")
        return {"record": rec}

    def delete_record(self, app_token: str, table_id: str, record_id: str) -> dict[str, Any]:
        self.calls.append(("delete", table_id))
        mode = self._hook("delete")
        if mode == "before":
            raise TimeoutError("delete request rejected by transport")
        self.tables[table_id] = [r for r in self.tables[table_id] if r["record_id"] != record_id]
        if mode == "after":
            raise TimeoutError("delete response lost")
        return {"deleted": True}

    def seed(self, data_type: str, fields: dict[str, Any]) -> str:
        table = sync_mod.TABLE_IDS[data_type]
        self.rec += 1
        rid = f"seed-{self.rec}"
        self.tables[table].append({"record_id": rid, "fields": self._with_formula(table, fields)})
        return rid

    def mutations(self, table: str | None = None) -> list[tuple[str, str]]:
        return [c for c in self.calls if c[0] != "list" and (table is None or c[1] == table)]

    def rows(self, data_type: str) -> list[dict[str, Any]]:
        return self.tables[sync_mod.TABLE_IDS[data_type]]


def make(payload: dict[str, Any] | None = None) -> tuple[FakeDB, FakeBitable, FeishuDailySync, dict[str, Any]]:
    db, bitable = FakeDB(), FakeBitable()
    sync = FeishuDailySync(db=db, client=bitable, clock_ms=lambda: NOW)
    request = {"shop_id": SHOP, "run_date": DAY, "shop_name": NAME, "task_id": "sync-1"}
    request.update(payload or {})
    return db, bitable, sync, request


def test_all_tables_map_and_repeat_is_idempotent() -> None:
    db, bitable, sync, payload = make()
    db.add_snapshot(STABLE, [{"data": ad_data()}])
    db.add_snapshot(W_DETAIL, [{"data": ad_data("3001", "6.70")}])
    db.add_snapshot(SUMMARY, [{"data": summary_data()}])
    db.add_snapshot(PRODUCT, [{"data": product_data()}])
    result = sync.run(payload)
    assert result["ok"] is True
    assert {k: v["created"] for k, v in result["tables"].items()} == {STABLE: 1, W_DETAIL: 1, SUMMARY: 1, PRODUCT: 1}
    assert len(bitable.mutations()) == 4
    ad = bitable.rows(STABLE)[0]["fields"]
    assert ad["数据日期"] == date_to_ms(DAY) and ad["店铺ID"] == SHOP and ad["店铺名称"] == NAME
    assert "统计日期" not in ad
    assert ad["净成交笔数"] == 3 and ad["日预算限额"] == 300 and ad["推广花费"] == 10.5
    assert ad["曝光量"] == 1200 and ad["点击率"] == 3.0 and ad["点击转化率"] == 11.11
    assert ad["任务ID"] == "collect-task-1" and ad["采集时间"] == NOW
    assert json.loads(ad["扩展指标JSON"])["gmv"] == "120.00"
    assert ad["唯一键"] == f"{DAY}_{NAME}_1001"
    summary = bitable.rows(SUMMARY)[0]["fields"]
    # 未知整数状态只保留原码，不猜测文案；其它数值字段仍可独立同步。
    assert summary["计划状态"] == "" and summary["花费"] == 10.5 and summary["mall_id"] == "m-1"
    assert summary["唯一键"] == f"{DAY}_{NAME}"
    product = bitable.rows(PRODUCT)[0]["fields"]
    assert product["新增商品访客数"] == 1234 and product["成交转化率"] == 12.35
    assert product["商品浏览量"] == 8888 and product["成交买家数"] == 1024 and product["成交订单数"] == 8
    assert json.loads(product["解码字段JSON"])["payOrdrCnt"] == "8"
    assert all(e["status"] == "synced" for e in db.ledger.values())
    # 所有成功写入前都有 sending 占位记录，且占位提交发生在飞书调用之前。
    assert any("retry_count=retry_count+1" in sql for sql in db.sql)
    result2 = sync.run(payload)
    assert result2["ok"] is True and all(v["unchanged"] == 1 and v["created"] == 0 for v in result2["tables"].values())
    assert len(bitable.mutations()) == 4


def test_explicit_plan_status_is_copied() -> None:
    db, bitable, sync, payload = make({"data_types": [SUMMARY]})
    db.add_snapshot(SUMMARY, [{"data": summary_data(plan_status="托管投放中")}])
    assert sync.run(payload)["ok"] is True
    assert bitable.rows(SUMMARY)[0]["fields"]["计划状态"] == "托管投放中"


def test_changed_snapshot_updates_existing_formula_row() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data(spend="10.50")}])
    assert sync.run(payload)["ok"] is True
    rid = bitable.rows(STABLE)[0]["record_id"]
    db.add_snapshot(STABLE, [{"data": ad_data(spend="20.50")}])
    result = sync.run(payload)
    assert result["tables"][STABLE]["updated"] == 1 and result["tables"][STABLE]["created"] == 0
    assert [r["record_id"] for r in bitable.rows(STABLE)] == [rid]
    assert bitable.rows(STABLE)[0]["fields"]["推广花费"] == 20.5
    assert db.ledger[(STABLE, sync_mod.TABLE_IDS[STABLE], db.data[-1]["business_key_hash"])]["status"] == "synced"


def test_new_batch_with_same_content_refreshes_collected_at_on_same_row() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data(spend="10.50")}])
    assert sync.run(payload)["ok"] is True
    before = copy.deepcopy(bitable.rows(STABLE))
    original_record_id = before[0]["record_id"]
    first_batch = db.data[0]["batch_id"]
    # 新批次可复用完全相同的内容哈希，但实际采集时间前进，应刷新时间并复用原飞书记录。
    new_batch = db.add_snapshot(STABLE, [{"data": ad_data(spend="10.50")}])
    result = sync.run(payload)
    assert result["ok"] is True
    assert result["tables"][STABLE]["updated"] == 1 and result["tables"][STABLE]["created"] == 0
    assert result["tables"][STABLE]["unchanged"] == 0
    rows = bitable.rows(STABLE)
    assert len(rows) == 1 and rows[0]["record_id"] == original_record_id
    assert rows[0]["fields"]["推广花费"] == before[0]["fields"]["推广花费"]
    assert rows[0]["fields"]["采集时间"] == before[0]["fields"]["采集时间"] + 300_000
    assert bitable.mutations() == [
        ("create", sync_mod.TABLE_IDS[STABLE]),
        ("update", sync_mod.TABLE_IDS[STABLE]),
    ]
    entry = next(iter(db.ledger.values()))
    assert entry["target_record_id"] == original_record_id
    assert entry["batch_id"] == new_batch and entry["data_id"] == db.data[-1]["id"]
    assert entry["status"] == "synced"
    # 省略保存新批次 id 也没有关系；显式断言可防止测试替身复用同一批次而失真。
    assert new_batch != first_batch and db.data[-1]["batch_id"] == new_batch


def test_collected_at_comes_from_snapshot_not_sync_clock_or_statistical_day() -> None:
    """采集时间用快照实际完成时刻，不能由同步时钟或统计日零点伪造。"""

    db, bitable, sync, payload = make({"data_types": [STABLE]})
    # 同步侧时钟故意调到另一个时刻；它只保留为旧构造参数的兼容入口，不参与写入。
    sync.clock_ms = lambda: NOW + 9_999_999
    actual = datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc)
    db.add_snapshot(STABLE, [{"data": ad_data()}], collected_at=actual)
    assert sync.run(payload)["ok"] is True
    fields = bitable.rows(STABLE)[0]["fields"]
    assert fields["数据日期"] == date_to_ms(DAY)
    assert "统计日期" not in fields
    assert fields["采集时间"] == int(actual.timestamp() * 1000)
    assert fields["采集时间"] != NOW + 9_999_999
    assert fields["采集时间"] != date_to_ms(DAY)


@pytest.mark.parametrize(
    "value",
    [datetime(2026, 12, 28, 7, 30), datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc)],
)
def test_collected_at_naive_and_aware_values_use_beijing_time(value: datetime) -> None:
    """无时区 DATETIME 按存储的北京时间解释；UTC 值换算为北京时间表示同一时刻。"""

    db, _, _, _ = make()
    db.add_snapshot(STABLE, [{"data": ad_data()}], collected_at=value)
    row = desired_row(STABLE, db.data[-1], day=DAY, shop_id=SHOP, shop_name=NAME, sync_task_id="t")
    expected = datetime(2026, 12, 28, 7, 30, tzinfo=timezone(timedelta(hours=8)))
    assert row.collected_at_ms == row.fields["采集时间"] == int(expected.timestamp() * 1000)


@pytest.mark.parametrize("bad_time", [None, "", "not-a-time", "2026-12-28T25:61:00"])
def test_missing_or_invalid_actual_collection_time_fails_before_write(bad_time: Any) -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data()}])
    db.data[-1]["collected_at"] = bad_time
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "invalid_snapshot"
    assert "实际采集时间" in result["error"]
    assert bitable.mutations() == [] and db.ledger == {}


def test_new_snapshot_removes_stale_goods() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data("1001")}, {"data": ad_data("1002")}])
    assert sync.run(payload)["tables"][STABLE]["created"] == 2
    db.add_snapshot(STABLE, [{"data": ad_data("1001")}])
    result = sync.run(payload)
    assert result["tables"][STABLE]["deleted"] == 1
    assert [r["fields"]["商品ID"] for r in bitable.rows(STABLE)] == ["1001"]
    deleted = [e for e in db.ledger.values() if e["status"] == "deleted"]
    assert len(deleted) == 1 and deleted[0]["target_record_id"] is None


def test_complete_empty_snapshot_clears_all_previous_rows() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data("1001")}, {"data": ad_data("1002")}])
    sync.run(payload)
    db.add_snapshot(STABLE, [])
    result = sync.run(payload)
    assert result["ok"] is True
    assert result["tables"][STABLE]["empty"] is True and result["tables"][STABLE]["deleted"] == 2
    assert bitable.rows(STABLE) == []
    assert all(e["status"] == "deleted" for e in db.ledger.values())
    again = sync.run(payload)
    assert again["tables"][STABLE]["deleted"] == 0 and again["tables"][STABLE]["empty"] is True
    assert len([c for c in bitable.calls if c[0] == "delete"]) == 2


@pytest.mark.parametrize("status,mode", [("running", "snapshot"), ("failed", "snapshot"), ("complete", "incremental")])
def test_missing_or_incomplete_snapshot_never_writes(status: str, mode: str) -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data()}], status=status, mode=mode)
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "missing_snapshot"
    assert bitable.mutations() == [] and db.ledger == {}


@pytest.mark.parametrize("operation", ["create", "before"])
def test_lost_create_receipt_reconciles_to_update_without_duplicate(operation: str) -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data()}])
    bitable.hooks["create"] = ["after" if operation == "create" else "before"]
    first = sync.run(payload)
    assert first["ok"] is False and first["error_code"] == "feishu_write_unknown"
    entry = next(iter(db.ledger.values()))
    assert entry["status"] == "unknown" and len(bitable.rows(STABLE)) == (1 if operation == "create" else 0)
    second = sync.run(payload)
    assert second["ok"] is True
    assert len(bitable.rows(STABLE)) == 1
    # 回执丢失有两种时点：after 表示远端已创建，重试走 update；before 表示请求未落地，重试会再次 create。
    assert len([c for c in bitable.calls if c[0] == "create"]) == (1 if operation == "create" else 2)
    assert len([c for c in bitable.calls if c[0] == "update"]) == (1 if operation == "create" else 0)
    current = next(iter(db.ledger.values()))
    assert current["status"] == "synced" and current["target_record_id"] == bitable.rows(STABLE)[0]["record_id"]


def test_lost_update_receipt_retries_same_record_id() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data(spend="10.50")}])
    sync.run(payload)
    rid = bitable.rows(STABLE)[0]["record_id"]
    db.add_snapshot(STABLE, [{"data": ad_data(spend="20.50")}])
    bitable.hooks["update"] = ["after"]
    first = sync.run(payload)
    assert first["ok"] is False and first["error_code"] == "feishu_write_unknown"
    assert bitable.rows(STABLE)[0]["fields"]["推广花费"] == 20.5
    second = sync.run(payload)
    assert second["ok"] is True and len(bitable.rows(STABLE)) == 1
    assert bitable.rows(STABLE)[0]["record_id"] == rid and len([c for c in bitable.calls if c[0] == "update"]) == 2
    assert len([c for c in bitable.calls if c[0] == "create"]) == 1


def test_lost_delete_receipt_does_not_delete_again() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data("1001")}, {"data": ad_data("1002")}])
    sync.run(payload)
    db.add_snapshot(STABLE, [{"data": ad_data("1001")}])
    bitable.hooks["delete"] = ["after"]
    first = sync.run(payload)
    assert first["ok"] is False and first["error_code"] == "feishu_delete_unknown"
    assert [r["fields"]["商品ID"] for r in bitable.rows(STABLE)] == ["1001"]
    unknown = next(e for e in db.ledger.values() if e["status"] == "unknown")
    assert unknown["target_record_id"] is not None
    second = sync.run(payload)
    assert second["ok"] is True and second["tables"][STABLE]["deleted"] == 0
    assert unknown["status"] == "deleted" and unknown["target_record_id"] is None
    assert len([c for c in bitable.calls if c[0] == "delete"]) == 1


def test_conflicting_shop_on_same_formula_is_never_overwritten() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data()}])
    old = ad_data()
    old_fields = {k: v for k, v in bitable._with_formula(sync_mod.TABLE_IDS[STABLE], {
        "数据日期": date_to_ms(DAY), "店铺ID": "other-shop", "店铺名称": NAME, "商品ID": "1001", "推广花费": 1,
    }).items() if k != "唯一键"}
    rid = bitable.seed(STABLE, old_fields)
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "target_conflict"
    assert bitable.rows(STABLE)[0]["record_id"] == rid and bitable.rows(STABLE)[0]["fields"]["店铺ID"] == "other-shop"
    assert bitable.mutations() == [] and db.ledger == {}


def test_unmanaged_stale_row_blocks_entire_run_before_any_create() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data("1001")}])
    manual = {"数据日期": date_to_ms(DAY), "店铺ID": SHOP, "店铺名称": NAME, "商品ID": "manual", "推广花费": 99}
    rid = bitable.seed(STABLE, manual)
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "unmanaged_target_row"
    assert bitable.mutations() == [] and db.ledger == {}
    assert [r["record_id"] for r in bitable.rows(STABLE)] == [rid]


def test_shop_name_comes_from_config_when_payload_omits_it() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    payload.pop("shop_name")
    db.add_snapshot(STABLE, [{"data": ad_data()}])
    assert sync.run(payload)["ok"] is True
    assert bitable.rows(STABLE)[0]["fields"]["店铺名称"] == NAME
    assert bitable.mutations() == [("create", sync_mod.TABLE_IDS[STABLE])]


def test_shop_name_unavailable_fails_before_target_write() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    payload.pop("shop_name")
    bitable.config = []
    db.add_snapshot(STABLE, [{"data": ad_data()}])
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "shop_name_unavailable"
    assert bitable.mutations() == [] and db.ledger == {}


def test_shop_scope_isolation_keeps_other_shops_rows() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    other = {**payload, "shop_id": "900002", "shop_name": "另一店", "task_id": "sync-2"}
    db.add_snapshot(STABLE, [{"data": ad_data("1001", shop=SHOP)}])
    db.add_snapshot(STABLE, [{"data": ad_data("9001", shop="900002")}], scope="900002")
    assert sync.run(payload)["ok"] is True
    assert sync.run(other)["ok"] is True
    db.add_snapshot(STABLE, [])
    assert sync.run(payload)["ok"] is True
    remaining = bitable.rows(STABLE)
    assert len(remaining) == 1 and remaining[0]["fields"]["店铺ID"] == "900002"
    assert remaining[0]["fields"]["商品ID"] == "9001"


@pytest.mark.parametrize("mutate,code", [
    (lambda d: d.update(conversion_rate="不是百分比%"), "mapping_failed"),
    (lambda d: d.update(new_goods_visitors="1.5"), "mapping_failed"),
    (lambda d: d.update(shop_id="forged-shop"), "scope_mismatch"),
])
def test_invalid_snapshot_fails_before_any_write(mutate, code: str) -> None:
    db, bitable, sync, payload = make({"data_types": [PRODUCT]})
    bad = product_data()
    mutate(bad)
    db.add_snapshot(PRODUCT, [{"data": bad}])
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == code
    assert bitable.mutations() == [] and db.ledger == {}


@pytest.mark.parametrize("change", [
    {"run_date": "2026-12-27T00:00:00"}, {"run_date": "2026-02-30"}, {"shop_id": ""},
    {"data_types": []}, {"data_types": ["invented"]},
])
def test_invalid_payload_rejected(change: dict[str, Any]) -> None:
    db, bitable, sync, payload = make(change)
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "invalid_payload"
    assert bitable.calls == [] and db.sql == []


def test_concurrent_lock_holder_returns_structured_failure() -> None:
    db, bitable, sync, payload = make()
    cur = db.cur
    original = cur.execute

    def no_lock(sql: str, params: tuple[Any, ...] = ()) -> None:
        if "GET_LOCK" in sql:
            cur.rows = [{"acquired": 0}]
        else:
            original(sql, params)

    cur.execute = no_lock  # type: ignore[method-assign]
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "sync_in_progress"
    assert bitable.mutations() == [] and db.ledger == {}
    # 未拿到锁的调用方不能释放其他任务的锁，否则会把并发保护本身拆掉。
    assert not any("RELEASE_LOCK" in sql for sql in db.sql)


def test_formula_namespace_and_shop_scope_locks_cover_both_conflict_domains() -> None:
    _, _, sync, _ = make()
    first = sync_mod._validate_request({"shop_id": "900001", "run_date": DAY, "shop_name": NAME})
    second = sync_mod._validate_request({"shop_id": "900002", "run_date": DAY, "shop_name": NAME})
    other_name = sync_mod._validate_request({"shop_id": "900001", "run_date": DAY, "shop_name": "另一店"})
    original = sync._lock_names(first, NAME)
    # 不同店铺 ID 但名称相同：共享公式命名空间锁。
    assert len(set(original) & set(sync._lock_names(second, NAME))) == 1
    # 同一店铺 ID 但改名：共享范围锁，防止清理逻辑跨名称并发误删。
    assert len(set(original) & set(sync._lock_names(other_name, "另一店"))) == 1
    # 名称和范围都不同：不共享任何锁，可按不同维度并行。
    both_different = sync._lock_names(second, "另一店")
    assert set(original).isdisjoint(both_different)
    assert list(original) == sorted(original) and all(len(name) <= 64 for name in original)


def test_stale_unknown_create_without_record_id_is_recognized_for_delete() -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data("1001")}])
    bitable.hooks["create"] = ["after"]
    assert sync.run(payload)["ok"] is False
    entry = next(iter(db.ledger.values()))
    assert entry["status"] == "unknown" and entry["target_record_id"] is None
    # 新快照为空，且账本没有拿到新增回执中的 record_id；仍要通过上次发送的数据识别并删除。
    db.add_snapshot(STABLE, [])
    result = sync.run(payload)
    assert result["ok"] is True and result["tables"][STABLE]["deleted"] == 1
    assert bitable.rows(STABLE) == [] and entry["status"] == "deleted"


def test_desired_row_does_not_mutate_source_data() -> None:
    source = ad_data("1001")["metrics"]
    before = copy.deepcopy(source)
    data = ad_data("1001")
    data["metrics"] = source
    db, _, _, _ = make()
    db.add_snapshot(STABLE, [{"data": data}])
    row = desired_row(STABLE, db.data[-1], day=DAY, shop_id=SHOP, shop_name=NAME, sync_task_id="t")
    assert row.fields["净成交笔数"] == 3
    assert row.fields["采集时间"] == NOW
    assert source == before


@pytest.mark.parametrize("wire", ["{broken", '"字符串"', "[1,2]", None])
def test_invalid_json_snapshot_fails_before_any_write(wire: Any) -> None:
    db, bitable, sync, payload = make({"data_types": [STABLE]})
    db.add_snapshot(STABLE, [{"data": ad_data()}])
    db.data[-1]["data"] = wire
    result = sync.run(payload)
    assert result["ok"] is False and result["error_code"] == "invalid_snapshot"
    assert bitable.mutations() == [] and db.ledger == {}
