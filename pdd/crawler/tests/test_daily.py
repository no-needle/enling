"""每日利润采集：计划展开、单元状态机、失败路径及原采集器的单类型过滤。"""

# copy：模拟飞书读写时深拷贝，避免测试替身与调用方共享可变字段。
from copy import deepcopy
# typing：测试替身类型标注。
from typing import Any

# pytest：异常断言与 monkeypatch fixture。
import pytest

from profit_crawler import daily_unit, job
from profit_crawler.daily_plan import run_daily_plan
from profit_crawler.daily_status import DailyStatusBook, plain_text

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


def test_daily_status_is_upserted_and_shop_summary_waits_for_all_types():
    client = FakeBitable([_config_row(scopes=["全店托管"])])
    book = DailyStatusBook(client=client, app_token=APP, config_table_id=CONFIG, log_table_id=LOG, clock=lambda: 123456)
    summary = _item_for("whole_shop_summary")
    detail = _item_for("whole_shop_detail")
    book.begin(summary)
    log = client.tables[LOG]
    assert len(log) == 1 and log[0]["fields"]["状态"] == "运行中" and log[0]["fields"]["采集范围"] == "全店托管"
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


def test_plain_text_normalizes_feishu_values():
    assert plain_text([{"type": "text", "text": " SHOP-"} , {"text": "A "}]) == "SHOP-A"
    assert plain_text(["稳定成本推广", "全店托管"]) == "稳定成本推广,全店托管"
    assert plain_text(None) == ""
