"""每日利润采集：计划展开、单元状态机、失败路径及原采集器的单类型过滤。"""

# copy：模拟飞书读写时深拷贝，避免测试替身与调用方共享可变字段。
from copy import deepcopy
# datetime：构造跨 UTC 日界、北京时间零点以及统计日的确定性时钟。
from datetime import date, datetime, timedelta, timezone
# typing：测试替身类型标注。
from typing import Any

# pytest：异常断言与 monkeypatch fixture。
import pytest

from applications.pdd_daily_unit.src import workflow as daily_unit
from applications.pdd_daily_plan.src.workflow import run_daily_plan, default_report_date
from domains.pdd_profit import job
from domains.pdd_profit.daily_status import DailyStatusBook, plain_text

APP = "app-test"
CONFIG = "tbl-config"
LOG = "tbl-log"


class FakeBitable:
    """只实现台账用到的 list/create/update，字段值保持飞书原始形态。"""

    def __init__(self, rows: list[dict[str, Any]]):
        self.tables = {CONFIG: deepcopy(rows), LOG: []}
        self.counter = 0
        self.calls: list[tuple[str, str]] = []

    def list_records(self, app_token, table_id, **kwargs):
        self.calls.append(("list", table_id))
        return deepcopy(self.tables[table_id])

    def create_record(self, app_token, table_id, fields):
        self.calls.append(("create", table_id))
        self.counter += 1
        record_id = f"rec-{self.counter}"
        self.tables[table_id].append({"record_id": record_id, "fields": deepcopy(fields)})
        return {"record": {"record_id": record_id}}

    def update_record(self, app_token, table_id, record_id, fields):
        self.calls.append(("update", table_id))
        for row in self.tables[table_id]:
            if row["record_id"] == record_id:
                row["fields"].update(deepcopy(fields))
                return {"record": {"record_id": record_id}}
        raise AssertionError(f"unknown record_id: {record_id}")


def _config_row(record_id="cfg-a", shop_id="SHOP-A", scopes=None, enabled=True):
    return {
        "record_id": record_id,
        "fields": {
            "店铺ID": shop_id,
            "店铺名称": "测试拼多多店",
            "mall_id": "MALL-1",
            "采集范围": scopes if scopes is not None else ["稳定成本推广", "全店托管", "商品总成交"],
            "是否启用": enabled,
            "设备ID": "box-a",
            "账号备注": "备注不是调度账号名",
        },
    }


def _item_for(data_type="stable_cost_detail"):
    return {
        "unit_key": f"RUN-1:SHOP-A:{data_type}",
        "run_id": "RUN-1",
        "run_date": "2026-12-27",
        "shop_id": "SHOP-A",
        "shop_key": "SHOP-A",
        "data_type": data_type,
    }


def test_plan_expands_enabled_shop_and_skips_unsupported_bi():
    rows = [
        _config_row(scopes=["稳定成本推广", "全店托管", "BI利润"]),
        _config_row("cfg-off", "SHOP-OFF", ["商品总成交"], enabled=False),
    ]
    client = FakeBitable(rows)
    result = run_daily_plan({"run_id": "RUN-1", "run_date": "2026-12-27"}, client=client, app_token=APP, table_id=CONFIG)
    assert result["ok"] is True
    assert [item["data_type"] for item in result["items"]] == [
        "stable_cost_detail", "whole_shop_summary", "whole_shop_detail",
    ]
    assert len({item["unit_key"] for item in result["items"]}) == 3
    assert all(item["shop_key"] == "SHOP-A" and item["device_id"] == "box-a" for item in result["items"])
    assert all("account_name" not in item and item["account_note"] == "备注不是调度账号名" for item in result["items"])
    assert result["skipped"][0]["scope"] == "BI利润" and result["summary"] == {"enabled_shops": 1, "units": 3, "skipped": 1}


def test_plan_rejects_unknown_scope_and_bad_date():
    client = FakeBitable([_config_row(scopes=["未知范围"])])
    result = run_daily_plan({"run_id": "RUN-1", "run_date": "2026-12-27"}, client=client, app_token=APP, table_id=CONFIG)
    assert result["ok"] is False and result["status"] == "invalid_config"
    bad = run_daily_plan({"run_id": "RUN-1", "run_date": "20261227"}, client=client, app_token=APP, table_id=CONFIG)
    assert bad["ok"] is False and bad["status"] == "invalid_payload"


def test_default_report_date_is_beijing_yesterday_across_utc_boundary():
    utc_now = datetime(2026, 12, 27, 16, 30, tzinfo=timezone.utc)
    # UTC 还是 27 日，但北京时间已是 28 日 00:30，因此日报统计日是 27 日。
    assert default_report_date(utc_now) == date(2026, 12, 27)
    # 不带时区的值按北京时间理解：27 日 23:30 的昨日是 26 日。
    assert default_report_date(datetime(2026, 12, 27, 23, 30)) == date(2026, 12, 26)


def test_plan_defaults_to_yesterday_and_accepts_data_date_alias():
    client = FakeBitable([_config_row(scopes=["稳定成本推广"])])
    fixed_now = datetime(2026, 12, 28, 15, 18, tzinfo=timezone(timedelta(hours=8)))
    result = run_daily_plan({"run_id": "RUN-1"}, client=client, app_token=APP, table_id=CONFIG, now=fixed_now)
    assert result["ok"] is True
    assert result["run_date"] == result["data_date"] == "2026-12-27"
    assert result["items"][0]["data_date"] == result["items"][0]["run_date"] == "2026-12-27"
    explicit = run_daily_plan(
        {"run_id": "RUN-2", "data_date": "2026-12-20"}, client=client, app_token=APP, table_id=CONFIG, now=fixed_now,
    )
    assert explicit["ok"] is True and explicit["data_date"] == explicit["items"][0]["run_date"] == "2026-12-20"
    conflict = run_daily_plan(
        {"run_id": "RUN-3", "data_date": "2026-12-20", "run_date": "2026-12-21"},
        client=client, app_token=APP, table_id=CONFIG, now=fixed_now,
    )
    assert conflict["ok"] is False and conflict["status"] == "invalid_payload" and "不一致" in conflict["error"]


def test_plan_and_unit_clamp_today_or_future_to_yesterday():
    """旧任务快照即使显式写今天/未来，也不能把不完整的今日当作日报。"""

    fixed_now = datetime(2026, 12, 28, 15, 45, tzinfo=timezone(timedelta(hours=8)))
    client = FakeBitable([_config_row(scopes=["稳定成本推广"])])
    for supplied in ("2026-12-28", "2026-12-30"):
        planned = run_daily_plan(
            {"run_id": "RUN-TODAY", "run_date": supplied},
            client=client, app_token=APP, table_id=CONFIG, now=fixed_now,
        )
        assert planned["ok"] is True
        assert planned["run_date"] == planned["data_date"] == "2026-12-27"
        assert planned["items"][0]["run_date"] == "2026-12-27"

        book = DailyStatusBook(client=client, app_token=APP, config_table_id=CONFIG, log_table_id=LOG, clock=lambda: 99)
        captured = {}
        item = planned["items"][0]
        item.update({"run_id": "RUN-TODAY", "unit_key": "RUN-TODAY:SHOP-A:stable_cost_detail"})
        result = daily_unit.run_daily_unit(
            {"item": item},
            collector=lambda p: captured.update(p) or {"ok": True, "records": 1, "batch_ids": ["b-1"]},
            status_book=book,
            now=fixed_now,
        )
        assert result["ok"] is True
        assert result["run_date"] == result["data_date"] == "2026-12-27"
        assert captured["business_date"] == "2026-12-27"
        assert captured["unit_key"] == "RUN-TODAY:SHOP-A:stable_cost_detail"
        assert client.tables[LOG][0]["fields"]["数据日期"] == 1798300800000
        client.tables[LOG].clear()


def test_plan_ignores_whole_duplicate_shop_row_and_counts_once():
    """同一店铺重复启用时整行忽略后一行，不能合并其范围或重复统计。"""

    rows = [
        _config_row("cfg-first", "SHOP-A", ["稳定成本推广", "BI利润"]),
        _config_row("cfg-duplicate", "SHOP-A", ["全店托管", "BI利润"]),
    ]
    client = FakeBitable(rows)
    result = run_daily_plan(
        {"run_id": "RUN-1", "run_date": "2026-12-27"},
        client=client,
        app_token=APP,
        table_id=CONFIG,
    )

    assert result["ok"] is True
    assert [item["data_type"] for item in result["items"]] == ["stable_cost_detail"]
    assert all(item["config_record_id"] == "cfg-first" for item in result["items"])
    assert len(result["skipped"]) == 1
    assert result["skipped"][0]["shop_id"] == "SHOP-A"
    assert result["skipped"][0]["scope"] == "BI利润"
    assert result["summary"] == {"enabled_shops": 1, "units": 1, "skipped": 1}


def test_daily_status_is_upserted_and_shop_summary_waits_for_all_types():
    client = FakeBitable([_config_row(scopes=["全店托管"])])
    book = DailyStatusBook(client=client, app_token=APP, config_table_id=CONFIG, log_table_id=LOG, clock=lambda: 123456)
    summary = _item_for("whole_shop_summary")
    detail = _item_for("whole_shop_detail")
    book.begin(summary)
    log = client.tables[LOG]
    assert len(log) == 1 and log[0]["fields"]["状态"] == "运行中" and log[0]["fields"]["采集范围"] == "全店托管"
    assert log[0]["fields"]["数据日期"] == 1798300800000 and "统计日期" not in log[0]["fields"]
    assert client.tables[CONFIG][0]["fields"]["最近采集状态"] == "运行中"
    book.begin(summary)  # 重试更新同一任务行而不是新增。
    assert len(log) == 1
    receipt = book.finish(summary, ok=True, record_count=12, batch_ids=["batch-1"])
    assert receipt["final_status"] == "成功" and len(log) == 1
    assert log[0]["fields"]["记录数"] == 12 and log[0]["fields"]["批次ID"] == "batch-1"
    # 同店全店明细单元尚未回写，配置表不能提前显示成功。
    assert client.tables[CONFIG][0]["fields"]["最近采集状态"] == "运行中"
    book.begin(detail)
    receipt = book.finish(detail, ok=False, record_count=0, error="接口超时")
    assert receipt["final_status"] == "失败"
    config = client.tables[CONFIG][0]["fields"]
    assert config["最近采集状态"] == "失败" and "interface" not in config["失败原因"]
    assert "接口超时" in config["失败原因"] and len(client.tables[LOG]) == 2


def test_daily_unit_success_preserves_taskhub_context(monkeypatch):
    client = FakeBitable([_config_row(scopes=["稳定成本推广"])])
    book = DailyStatusBook(client=client, app_token=APP, config_table_id=CONFIG, log_table_id=LOG, clock=lambda: 99)
    captured = {}

    def fake_collect(payload):
        captured.update(payload)
        return {"ok": True, "records": 2, "batch_ids": ["b-1"], "status": "complete"}

    payload = {
        "item": _item_for(),
        "shop_info": {"shop_key": "SHOP-A", "accounts": [{"account_name": "pdd员工"}]},
        "account_name": "pdd员工",
        "_worker_device_id": "runtime-box",
        "device_id": "config-box",
    }
    result = daily_unit.run_daily_unit(payload, collector=fake_collect, status_book=book)
    assert result["ok"] is True and result["status"] == "成功" and result["job"] == "pdd_daily_unit"
    assert result["records"] == 2 and captured["scopes"] == ["stable_cost"] and captured["data_types"] == ["stable_cost_detail"]
    assert captured["business_date"] == "2026-12-27" and captured["run_id"] == "RUN-1"
    assert captured["shop_info"]["shop_key"] == "SHOP-A" and captured["account_name"] == "pdd员工"
    assert captured["device_id"] == "runtime-box" and "item" not in captured
    assert client.tables[LOG][0]["fields"]["状态"] == "成功"
    assert client.tables[CONFIG][0]["fields"]["最近采集状态"] == "成功"


def test_daily_unit_accepts_data_date_only_and_rejects_conflicting_aliases():
    client = FakeBitable([_config_row(scopes=["稳定成本推广"])])
    book = DailyStatusBook(client=client, app_token=APP, config_table_id=CONFIG, log_table_id=LOG, clock=lambda: 99)
    captured = {}
    item = _item_for()
    item.pop("run_date")
    item["data_date"] = "2026-12-26"
    result = daily_unit.run_daily_unit(
        {"item": item},
        collector=lambda payload: captured.update(payload) or {"ok": True, "records": 1, "batch_ids": ["b-1"]},
        status_book=book,
    )
    assert result["ok"] is True and result["data_date"] == result["run_date"] == "2026-12-26"
    assert captured["business_date"] == "2026-12-26"
    called = []
    conflict = _item_for()
    conflict["data_date"] = "2026-12-26"
    bad = daily_unit.run_daily_unit(
        {"item": conflict}, collector=lambda payload: called.append(payload) or {"ok": True}, status_book=book,
    )
    assert bad["ok"] is False and bad["status"] == "invalid_payload" and "不一致" in bad["error"]
    assert called == []


def test_daily_unit_empty_and_exception_are_recorded():
    client = FakeBitable([_config_row(scopes=["商品总成交"])])
    book = DailyStatusBook(client=client, app_token=APP, config_table_id=CONFIG, log_table_id=LOG, clock=lambda: 1)
    empty = daily_unit.run_daily_unit({"item": _item_for("product_summary")},
                                      collector=lambda p: {"ok": True, "records": 0, "batch_ids": ["empty"]},
                                      status_book=book)
    assert empty["ok"] is True and empty["status"] == "空数据"
    assert client.tables[CONFIG][0]["fields"]["最近采集状态"] == "空数据"

    client2 = FakeBitable([_config_row(scopes=["商品总成交"])])
    book2 = DailyStatusBook(client=client2, app_token=APP, config_table_id=CONFIG, log_table_id=LOG, clock=lambda: 1)

    def boom(payload):
        raise RuntimeError("采集器炸了")

    failed = daily_unit.run_daily_unit({"item": _item_for("product_summary")}, collector=boom, status_book=book2)
    assert failed["ok"] is False and failed["status"] == "失败"
    assert "采集器炸了" in failed["error"]
    assert client2.tables[LOG][0]["fields"]["状态"] == "失败"
    assert client2.tables[CONFIG][0]["fields"]["最近采集状态"] == "失败"


def test_daily_unit_begin_failure_blocks_collection():
    called = []

    class Broken:
        def begin(self, item):
            raise RuntimeError("飞书挂了")

    result = daily_unit.run_daily_unit({"item": _item_for()}, collector=lambda p: called.append(p) or {"ok": True},
                                       status_book=Broken())
    assert result["ok"] is False and result["status"] == "status_start_failed" and not called


def test_daily_unit_status_finish_failure_keeps_persisted_batch_receipts():
    """采集已入库但飞书终态失败时，结果要保留批次号与被采集状态供人工核对。"""

    client = FakeBitable([_config_row(scopes=["稳定成本推广"])])
    book = DailyStatusBook(
        client=client,
        app_token=APP,
        config_table_id=CONFIG,
        log_table_id=LOG,
        clock=lambda: 1,
    )
    batches = [{"batch_id": "b-1", "data_type": "stable_cost_detail", "count": 2}]

    def fake_collect(payload):
        return {
            "ok": True,
            "status": "complete",
            "records": 2,
            "batch_ids": ["b-1"],
            "batches": batches,
        }

    def fail_finish(*args, **kwargs):
        raise RuntimeError("飞书终态写入超时")

    book.finish = fail_finish
    result = daily_unit.run_daily_unit(
        {"item": _item_for()}, collector=fake_collect, status_book=book
    )

    assert result["ok"] is False
    assert result["status"] == "status_finish_failed"
    assert result["records"] == 2
    assert result["batch_ids"] == ["b-1"]
    assert result["batches"] == batches
    assert result["collection_ok"] is True
    assert result["collection_status"] == "complete"
    assert "飞书终态写入超时" in result["error"]


def test_job_data_types_filter_only_persists_selected_snapshot(monkeypatch):
    saved = []

    class Store:
        def save_snapshot(self, records, **kwargs):
            saved.append((list(records), kwargs))
            return {"batch_id": "b-detail", "count": 0}

    class Client:
        def ensure_anti(self):
            pass

    seen = {}

    class Pipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task, **kwargs):
            seen.update(kwargs)
            return []  # 真实 WholeShopCollector 还会返回 summary，编排层负责过滤。

    monkeypatch.setattr(job, "CollectionStore", Store)
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, Client()))
    monkeypatch.setattr(job, "ProfitPipeline", Pipeline)
    result = job.run_collection_job({
        "shop_id": "SHOP-A", "business_date": "2026-12-27", "scopes": ["whole_shop"],
        "data_types": ["whole_shop_detail"], "run_id": "RUN-1",
    })
    assert result["ok"] is True and seen["data_types"] == ["whole_shop_detail"]
    assert len(saved) == 1 and saved[0][1]["data_type"] == "whole_shop_detail"
    assert saved[0][1]["run_id"] == "RUN-1" and result["records"] == 0


def test_job_explicit_today_is_clamped_before_collection(monkeypatch):
    class Store:
        def save_snapshot(self, records, **kwargs):
            return {"batch_id": "b-empty", "count": 0}

    class Client:
        def ensure_anti(self):
            pass

    captured = {}

    class Pipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task, **kwargs):
            captured["business_date"] = task.business_date
            return []

    monkeypatch.setattr(job, "CollectionStore", Store)
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, Client()))
    monkeypatch.setattr(job, "ProfitPipeline", Pipeline)
    fixed_now = datetime(2026, 12, 28, 23, 59, tzinfo=timezone(timedelta(hours=8)))
    result = job.run_collection_job(
        {
            "shop_id": "SHOP-A", "business_date": "2026-12-28", "scopes": ["whole_shop"],
            "data_types": ["whole_shop_detail"], "run_id": "RUN-TODAY",
        },
        now=fixed_now,
    )
    assert result["ok"] is True and result["business_date"] == "2026-12-27"
    assert captured["business_date"] == date(2026, 12, 27)


def test_plain_text_normalizes_feishu_values():
    assert plain_text([{"type": "text", "text": " SHOP-"} , {"text": "A "}]) == "SHOP-A"
    assert plain_text(["稳定成本推广", "全店托管"]) == "稳定成本推广,全店托管"
    assert plain_text(None) == ""
