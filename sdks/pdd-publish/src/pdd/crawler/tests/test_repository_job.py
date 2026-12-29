"""仓储适配与任务编排测试；外部 MySQL 通过内存替身验证事务边界。"""

# contextlib：标准库构造 connection 上下文管理器。
from contextlib import contextmanager
from datetime import date
# json：标准库解析登记到 collect_schemas 的 Schema。
import json
# pathlib：标准库路径类型，测试里只用于检查 Session 路径字符串。
from pathlib import Path

import pytest

from domains.pdd_profit import job, repository
from pdd.crawler.profit_crawler.models import ProfitRecord


class FakeLog:
    def __init__(self):
        self.calls = []
        self.commits = 0
        self.rollbacks = 0


class FakeCursor:
    def __init__(self, log):
        self.log = log

    def execute(self, sql, params=None):
        self.log.calls.append((sql, params))

    def close(self):
        pass


class FakeConn:
    def __init__(self, log):
        self.log = log

    def commit(self):
        self.log.commits += 1

    def rollback(self):
        self.log.rollbacks += 1

    def close(self):
        pass


class FakeDB:
    def __init__(self):
        self.log = FakeLog()

    @contextmanager
    def connection(self):
        cursor = FakeCursor(self.log)
        conn = FakeConn(self.log)
        try:
            yield conn, cursor
        finally:
            cursor.close()
            conn.close()


def _stable_record(goods_id="1046132329112", scope="SHOP_001", business_date=date(2026, 12, 27)):
    return ProfitRecord(
        data_type="stable_cost_detail",
        scope_key=scope,
        business_key={"shop_id": scope, "goods_id": goods_id},
        business_date=business_date,
        data={
            "shop_id": scope,
            "goods_id": goods_id,
            "promotion_status": "推广中",
            "daily_budget": "110.00",
            "target_roi": "5.10",
            "spend": "0.91",
            "net_gmv": "0.00",
            "actual_roi": "0.00",
            "net_orders": 0,
        },
    )


def _product_record(goods_id="1046132329112", scope="SHOP_001", version=2, business_date=date(2026, 12, 27)):
    return ProfitRecord(
        data_type="product_summary",
        scope_key=scope,
        business_key={"shop_id": scope, "goods_id": goods_id},
        business_date=business_date,
        schema_version=version,
        data={
            "shop_id": scope,
            "goods_id": goods_id,
            "goods_name": "测试商品",
            "stat_date": business_date.isoformat(),
            "new_goods_visitors": "1,234",
            "conversion_rate": "12.35%",
            "decoded_fields": {"goodsUv": "1,234", "goodsVcr": "12.35%"},
        },
    )


def _whole_detail_record(goods_id="1046132329112", scope="SHOP_001", business_date=date(2026, 12, 27)):
    """构造全店托管商品明细替身；小样本只需满足仓储调用的记录形状。"""
    return ProfitRecord(
        data_type="whole_shop_detail",
        scope_key=scope,
        business_key={"shop_id": scope, "goods_id": goods_id},
        business_date=business_date,
        data={
            "shop_id": scope,
            "goods_id": goods_id,
            "promotion_status": "推广中",
            "daily_budget": "110.00",
            "target_roi": "5.10",
            "spend": "0.91",
            "net_gmv": "0.00",
            "actual_roi": "0.00",
            "net_orders": 0,
        },
    )


def test_register_schemas_contains_stable_cost_contract():
    db = FakeDB()
    store = repository.CollectionStore(db=db)
    store.register_schemas()
    assert db.log.commits == 1
    schema_inserts = [params for sql, params in db.log.calls if "INSERT INTO collect_schemas" in sql]
    # 首次上线登记 4 个 v1；商品接口确认真实结构后追加 v2，旧版本仍保留。
    assert len(schema_inserts) == sum(len(versions) for versions in repository.SCHEMA_VERSIONS.values()) == 5
    stable = next(params for params in schema_inserts if params[1] == "stable_cost_detail")
    schema = json.loads(stable[4])
    for field in ("goods_id", "promotion_status", "daily_budget", "target_roi", "spend", "net_gmv", "actual_roi", "net_orders"):
        assert field in schema["required"]
    assert schema["properties"]["goods_id"]["type"] == "string"
    assert schema["properties"]["actual_roi"]["description"].find("orderSpendNetRoi") >= 0


def test_register_product_schema_preserves_v1_and_publishes_strict_v2():
    db = FakeDB()
    store = repository.CollectionStore(db=db)
    store.register_schemas()
    product_rows = [
        params for sql, params in db.log.calls
        if "INSERT INTO collect_schemas" in sql and params[1] == "product_summary"
    ]
    assert [params[2] for params in product_rows] == [1, 2]
    v1 = json.loads(product_rows[0][4])
    v2 = json.loads(product_rows[1][4])
    # v1 保持旧定义，历史批次仍按旧 JSON Schema 解释。
    assert v1["required"] == ["shop_id", "goods_id", "new_goods_visitors", "conversion_rate"]
    assert v1["properties"]["new_goods_visitors"]["type"] == ["string", "number", "null"]
    # v2 增加统计日期与全量解码字段，核心指标为解码后的原样字符串。
    for field in ("shop_id", "goods_id", "stat_date", "new_goods_visitors", "conversion_rate"):
        assert field in v2["required"]
        assert v2["properties"][field]["description"]
    assert v2["properties"]["new_goods_visitors"]["type"] == "string"
    assert v2["properties"]["conversion_rate"]["type"] == "string"
    assert v2["properties"]["decoded_fields"]["type"] == "object"


def test_save_snapshot_creates_batch_and_part_in_one_transaction(monkeypatch):
    db = FakeDB()
    store = repository.CollectionStore(db=db)
    captured = {}

    def fake_save_records(cur, batch_id, part_key, records, **kwargs):
        captured.update(
            cur=cur, batch_id=batch_id, part_key=part_key, records=records, kwargs=kwargs
        )
        return len(records)

    monkeypatch.setattr(repository, "save_records", fake_save_records)
    record = _stable_record()
    result = store.save_snapshot(
        [record],
        data_type="stable_cost_detail",
        scope_key="SHOP_001",
        business_date=date(2026, 12, 27),
        task_id="TASK-1",
    )
    assert result["count"] == 1 and len(result["batch_id"]) == 32
    assert db.log.commits == 2  # Schema 登记一次，业务批次一次。
    batch_calls = [params for sql, params in db.log.calls if "INSERT INTO collect_batches" in sql]
    assert batch_calls and batch_calls[0][0:6] == (
        result["batch_id"], "pdd_crawler", "pdd", "stable_cost_detail", "SHOP_001", "SHOP_001"
    )
    part_calls = [params for sql, params in db.log.calls if "INSERT INTO collect_parts" in sql]
    assert part_calls == [(result["batch_id"], "all")]
    assert captured["batch_id"] == result["batch_id"]
    assert captured["part_key"] == "all"
    assert captured["records"] == [(record.business_key, record.data)]
    assert captured["kwargs"]["platform"] == "pdd"
    assert captured["kwargs"]["data_type"] == "stable_cost_detail"
    assert captured["kwargs"]["scope_key"] == "SHOP_001"
    assert captured["kwargs"]["business_date"] == "2026-12-27"
    assert captured["kwargs"]["schema_version"] == 1
    assert captured["kwargs"]["task_id"] == "TASK-1"


def test_save_empty_snapshot_still_creates_complete_batch(monkeypatch):
    db = FakeDB()
    store = repository.CollectionStore(db=db)
    captured = {}

    def fake_save_records(cur, batch_id, part_key, records, **kwargs):
        captured["records"] = records
        captured["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(repository, "save_records", fake_save_records)
    result = store.save_snapshot(
        [], data_type="stable_cost_detail", scope_key="SHOP_001", business_date=date(2026, 12, 27)
    )
    assert captured["records"] == []
    batch_calls = [params for sql, params in db.log.calls if "INSERT INTO collect_batches" in sql]
    assert batch_calls[0][-1] == 0  # expected_count 为 0，由公共 save_records 完成空快照。
    assert captured["kwargs"]["schema_version"] == 1


def test_save_product_snapshot_uses_v2_for_records_and_empty_batches(monkeypatch):
    db = FakeDB()
    store = repository.CollectionStore(db=db)
    captured = []

    def fake_save_records(cur, batch_id, part_key, records, **kwargs):
        captured.append({"records": list(records), "kwargs": kwargs})
        return len(records)

    monkeypatch.setattr(repository, "save_records", fake_save_records)
    store.save_snapshot(
        [_product_record()],
        data_type="product_summary",
        scope_key="SHOP_001",
        business_date=date(2026, 12, 27),
    )
    # 完整空快照也要按当前最新 v2 登记并写入，不能用旧 v1 覆盖。
    store.save_snapshot(
        [],
        data_type="product_summary",
        scope_key="SHOP_001",
        business_date=date(2026, 12, 27),
    )
    assert captured[0]["kwargs"]["schema_version"] == 2
    assert captured[0]["records"][0][1]["new_goods_visitors"] == "1,234"
    assert captured[1]["records"] == []
    assert captured[1]["kwargs"]["schema_version"] == 2
    with pytest.raises(ValueError, match="schema_version=2"):
        store.save_snapshot(
            [_product_record(version=1)],
            data_type="product_summary",
            scope_key="SHOP_001",
            business_date=date(2026, 12, 27),
        )


def test_save_snapshot_rolls_back_on_failure(monkeypatch):
    db = FakeDB()
    store = repository.CollectionStore(db=db)

    def fail_save_records(*args, **kwargs):
        raise RuntimeError("模拟公共仓储写入失败")

    monkeypatch.setattr(repository, "save_records", fail_save_records)
    with pytest.raises(RuntimeError):
        store.save_snapshot(
            [_stable_record()],
            data_type="stable_cost_detail",
            scope_key="SHOP_001",
            business_date=date(2026, 12, 27),
        )
    assert db.log.rollbacks == 1


def test_save_snapshot_rejects_scope_mismatch_before_db():
    db = FakeDB()
    store = repository.CollectionStore(db=db)
    with pytest.raises(ValueError, match="scope_key"):
        store.save_snapshot(
            [_stable_record(scope="SHOP_OTHER")],
            data_type="stable_cost_detail",
            scope_key="SHOP_001",
            business_date=date(2026, 12, 27),
        )
    assert db.log.calls == []


class FakeStore:
    def __init__(self):
        self.calls = []

    def save_snapshot(self, records, **kwargs):
        self.calls.append((list(records), kwargs))
        return {"batch_id": f"{len(self.calls):032d}", "count": len(list(records))}


class FakeClient:
    def __init__(self):
        self.anti_called = 0

    def ensure_anti(self):
        self.anti_called += 1


def _summary_record(scope="SHOP_001", business_date=date(2026, 12, 27)):
    return ProfitRecord(
        data_type="whole_shop_summary",
        scope_key=scope,
        business_key={"shop_id": scope, "plan_id": "7309907830"},
        business_date=business_date,
        data={
            "shop_id": scope,
            "plan_id": "7309907830",
            "daily_budget": "200.00",
            "target_roi": "7.84",
            "spend": "4.36",
            "net_gmv": "34.40",
            "actual_roi": "7.89",
            "net_orders": 3,
        },
    )


def test_job_real_flow_persists_all_expected_snapshots(monkeypatch):
    fake_store = FakeStore()
    fake_client = FakeClient()
    monkeypatch.setattr(job, "CollectionStore", lambda: fake_store)
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, fake_client))

    class FakePipeline:
        def __init__(self, client=None, product_endpoint=None):
            self.client = client
            self.product_endpoint = product_endpoint

        def collect(self, task):
            return [_summary_record(task.shop_id, task.business_date)]

    monkeypatch.setattr(job, "ProfitPipeline", FakePipeline)
    result = job.run_collection_job(
        {
            "shop_id": "SHOP_001",
            "business_date": "2026-12-27",
            "scopes": ["whole_shop"],
            "task_id": "TASK-9",
        }
    )
    assert result["ok"] is True
    assert result["status"] == "complete"
    assert result["records"] == 1
    assert len(result["batch_ids"]) == 2
    assert fake_client.anti_called == 1
    identities = [(kwargs["data_type"], len(records)) for records, kwargs in fake_store.calls]
    assert ("whole_shop_summary", 1) in identities
    assert ("whole_shop_detail", 0) in identities
    assert all(kwargs["task_id"] == "TASK-9" for _, kwargs in fake_store.calls)


def test_job_product_scope_persists_v2_record(monkeypatch):
    fake_store = FakeStore()
    monkeypatch.setattr(job, "CollectionStore", lambda: fake_store)
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, FakeClient()))

    class FakePipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task):
            return [_product_record(scope=task.shop_id)]

    monkeypatch.setattr(job, "ProfitPipeline", FakePipeline)
    result = job.run_collection_job(
        {"shop_id": "SHOP_001", "business_date": "2026-12-27", "scopes": ["product"]}
    )
    assert result["ok"] is True
    assert result["status"] == "complete"
    assert len(fake_store.calls) == 1
    records, kwargs = fake_store.calls[0]
    assert len(records) == 1 and records[0].schema_version == 2
    assert kwargs["data_type"] == "product_summary"
    assert kwargs["schema_version"] == 2


def test_job_requires_db_config_before_login(monkeypatch):
    def fail_store():
        raise RuntimeError("缺少 MYSQL_COLLECTION_DATABASE")

    monkeypatch.setattr(job, "CollectionStore", fail_store)
    result = job.run_collection_job(
        {"shop_id": "SHOP_001", "business_date": "2026-12-27", "dry_run": False}
    )
    assert result["ok"] is False
    assert result["status"] == "config_error"
    assert "MYSQL_COLLECTION_DATABASE" in result["error"]


def test_job_login_required(monkeypatch):
    monkeypatch.setattr(job, "CollectionStore", lambda: FakeStore())
    monkeypatch.setattr(job, "_crawler_login", lambda data: (None, None))
    result = job.run_collection_job(
        {"shop_id": "SHOP_001", "business_date": "2026-12-27"}
    )
    assert result["status"] == "login_required"


def test_job_collection_failure_is_reported(monkeypatch):
    monkeypatch.setattr(job, "CollectionStore", lambda: FakeStore())
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, FakeClient()))

    class FailingPipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task):
            raise RuntimeError("模拟接口失败")

    monkeypatch.setattr(job, "ProfitPipeline", FailingPipeline)
    result = job.run_collection_job(
        {"shop_id": "SHOP_001", "business_date": "2026-12-27"}
    )
    assert result["ok"] is False
    assert result["status"] == "collection_failed"
    assert result["report"]["block"] == ["模拟接口失败"]


def test_job_collection_failure_includes_api_body_summary(monkeypatch):
    """403 等非 2xx 异常应把网关 JSON 的短错误摘要带回 Worker 日志。"""

    monkeypatch.setattr(job, "CollectionStore", lambda: FakeStore())
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, FakeClient()))

    class FakeApiError(RuntimeError):
        code = 403
        body = {"error_msg": "forbidden gateway detail", "secret": "must-not-log"}

    class FailingPipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task):
            raise FakeApiError("HTTP 403 Forbidden")

    monkeypatch.setattr(job, "ProfitPipeline", FailingPipeline)
    result = job.run_collection_job(
        {"shop_id": "SHOP_001", "business_date": "2026-12-27"}
    )

    message = result["report"]["block"][0]
    assert "HTTP 403 Forbidden" in message
    assert "error_msg=forbidden gateway detail" in message
    assert "must-not-log" not in message


def test_job_persist_failure_is_reported(monkeypatch):
    class FailingStore(FakeStore):
        def save_snapshot(self, records, **kwargs):
            raise RuntimeError("模拟数据库写入失败")

    monkeypatch.setattr(job, "CollectionStore", lambda: FailingStore())
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, FakeClient()))

    class FakePipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task):
            return [_summary_record(task.shop_id)]

    monkeypatch.setattr(job, "ProfitPipeline", FakePipeline)
    result = job.run_collection_job(
        {"shop_id": "SHOP_001", "business_date": "2026-12-27"}
    )
    assert result["ok"] is False
    assert result["status"] == "persist_failed"


def test_job_taskhub_standard_payload_runs_without_manual_shop_id(monkeypatch):
    """复现网关标准 payload：只有店铺/账号上下文和 scopes，也应直接进入真实流程。"""

    fake_store = FakeStore()
    fake_client = FakeClient()
    captured = {}

    monkeypatch.setattr(job, "_report_date", lambda: date(2026, 12, 26))
    monkeypatch.setattr(job, "CollectionStore", lambda: fake_store)

    def fake_login(data):
        captured["payload"] = data
        return {"mode": "mock"}, fake_client

    monkeypatch.setattr(job, "_crawler_login", fake_login)

    class FakePipeline:
        def __init__(self, client=None, product_endpoint=None):
            self.client = client

        def collect(self, task):
            captured["task"] = task
            return [_summary_record(task.shop_id, task.business_date)]

    monkeypatch.setattr(job, "ProfitPipeline", FakePipeline)
    payload = {
        "_worker_device_id": "waai035",
        "account_name": "测试店:数据员",
        "run_device_id": ["waai035"],
        "scopes": ["whole_shop"],
        "shop": "测试店",
        "shop_info": {
            "shop_key": "STORE_KEY_001",
            "name": "测试店",
            "accounts": [
                {
                    "account_name": "测试店:数据员",
                    "enabled": True,
                    "phone": "13800000000",
                    "login_id": "synthetic-login",
                    "password": "synthetic-password",
                }
            ],
        },
        "子账号": "测试店:数据员",
        "销售店铺": "测试店",
        "销售渠道": "拼多多",
    }

    result = job.run_collection_job(payload)

    assert result["ok"] is True
    assert result["status"] == "complete"
    assert result["shop_id"] == "STORE_KEY_001"
    assert result["business_date"] == "2026-12-26"
    assert result["scopes"] == ["whole_shop"]
    assert result["records"] == 1
    assert captured["payload"] == payload
    assert captured["task"].shop_id == "STORE_KEY_001"
    assert captured["task"].scopes == ["whole_shop"]
    assert fake_client.anti_called == 1
    assert [kwargs["data_type"] for _, kwargs in fake_store.calls] == [
        "whole_shop_summary",
        "whole_shop_detail",
    ]
    assert all(kwargs["scope_key"] == "STORE_KEY_001" for _, kwargs in fake_store.calls)
    assert all(kwargs["device_id"] == "waai035" for _, kwargs in fake_store.calls)


def test_job_taskhub_context_defaults_to_all_scopes_for_yesterday(monkeypatch):
    """恩零 未传 scopes/business_date 时采北京时间昨日全部三个业务范围。"""

    fake_store = FakeStore()
    monkeypatch.setattr(job, "_report_date", lambda: date(2026, 12, 26))
    monkeypatch.setattr(job, "CollectionStore", lambda: fake_store)
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, FakeClient()))

    class FakePipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task):
            # 三类数据可能包含同一商品 ID，编排层必须允许保留并分别落库。
            return [
                _stable_record(scope=task.shop_id, business_date=task.business_date),
                _summary_record(scope=task.shop_id, business_date=task.business_date),
                _whole_detail_record(scope=task.shop_id, business_date=task.business_date),
                _product_record(scope=task.shop_id, business_date=task.business_date),
            ]

    monkeypatch.setattr(job, "ProfitPipeline", FakePipeline)
    result = job.run_collection_job(
        {
            "_worker_device_id": "waai035",
            "shop_info": {"shop_key": "STORE_KEY_002", "name": "测试二店"},
        }
    )

    assert result["ok"] is True
    assert result["status"] == "complete"
    assert result["shop_id"] == "STORE_KEY_002"
    assert result["business_date"] == "2026-12-26"
    assert result["scopes"] == ["stable_cost", "whole_shop", "product"]
    assert result["records"] == 4
    assert [kwargs["data_type"] for _, kwargs in fake_store.calls] == [
        "stable_cost_detail",
        "whole_shop_summary",
        "whole_shop_detail",
        "product_summary",
    ]
    assert [kwargs["schema_version"] for _, kwargs in fake_store.calls] == [1, 1, 1, 2]


def test_job_normalizes_chinese_comma_and_duplicate_scopes(monkeypatch):
    """恩零 多选可能序列化成中文逗号串，重复范围必须在调用采集器前收敛。"""

    fake_store = FakeStore()
    captured = {}
    monkeypatch.setattr(job, "CollectionStore", lambda: fake_store)
    monkeypatch.setattr(job, "_crawler_login", lambda data: ({"mode": "mock"}, FakeClient()))

    class FakePipeline:
        def __init__(self, **kwargs):
            pass

        def collect(self, task):
            captured["task"] = task
            return []

    monkeypatch.setattr(job, "ProfitPipeline", FakePipeline)
    result = job.run_collection_job(
        {
            "shop_id": "SHOP_001",
            "business_date": "2026-12-27",
            "scopes": "stable_cost，product, stable_cost",
        }
    )

    assert result["ok"] is True
    assert result["scopes"] == ["stable_cost", "product"]
    assert captured["task"].scopes == ["stable_cost", "product"]
    assert [kwargs["data_type"] for _, kwargs in fake_store.calls] == [
        "stable_cost_detail",
        "product_summary",
    ]


def test_job_rejects_compact_business_date_before_login():
    """紧凑日期会被 Python 解析，但必须拒绝，确保 MySQL/飞书统一 YYYY-MM-DD。"""

    result = job.run_collection_job(
        {"shop_id": "SHOP_001", "business_date": "20261227", "dry_run": True}
    )
    assert result["ok"] is False
    assert result["status"] == "invalid_payload"
    assert "YYYY-MM-DD" in result["error"]


def test_crawler_login_reuses_publish_shop_account_and_prepares_client(monkeypatch):
    """登录应优先用 恩零 店铺账号，并经 pdd_publish 的准备流程，不另起一套。"""

    # 模拟共享账号解析层，采集运行库不再依赖上架应用。
    from pdd.session import task_account
    from taskhub_core import defaults
    from pdd.session import prepare
    from pdd.session import store as session_store

    class FakeAccountStore:
        def path_for(self, alias):
            return Path("C:/synthetic-sessions") / f"{alias}.json"

    fake_client = FakeClient()
    fake_client.auto_persist = False
    captured = {}

    def fake_prepare(opts, shop):
        captured["opts"] = opts
        captured["shop"] = shop
        return fake_client

    monkeypatch.setattr(session_store, "AccountStore", FakeAccountStore)
    monkeypatch.setattr(defaults, "resolve_cdp_url", lambda value: "http://127.0.0.1:9222")
    monkeypatch.setattr(prepare, "_prepare_client", fake_prepare)
    monkeypatch.setattr(task_account, "_task_session_account", lambda data, info: "pdd_测试店")
    monkeypatch.setattr(
        task_account,
        "_login_credentials_from_shop",
        lambda data, info: ("测试店:数据员", "synthetic-password", "13800000000"),
    )
    payload = {
        "account_name": "测试店:数据员",
        "shop": "测试店",
        "shop_info": {"shop_key": "STORE_KEY_001", "name": "测试店"},
        "子账号": "测试店:数据员",
        "销售店铺": "测试店",
    }

    summary, client = job._crawler_login(payload)

    assert client is fake_client
    assert client.auto_persist is True
    assert summary == {"mode": "auto", "account": "pdd_测试店"}
    opts = captured["opts"]
    assert captured["shop"] == "测试店"
    assert opts.account == "pdd_测试店"
    assert opts.login_account == "测试店:数据员"
    assert opts.login_password == "synthetic-password"
    assert opts.login_phone == "13800000000"
    assert opts.auto_login is True
    assert opts.cdp_url == "http://127.0.0.1:9222"
    assert str(opts.session_path).replace("\\", "/").endswith("pdd_测试店.json")
