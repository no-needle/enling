"""利润字段模型与任务注册冒烟测试。"""

from datetime import date

import pytest

from domains.pdd_profit.job import run_collection_job
from pdd.crawler.profit_crawler.models import ProfitRecord, validate_record


def _stable_data(**overrides):
    data = {
        "goods_id": "1046132329112",
        "promotion_status": "推广中",
        "daily_budget": "110.00",
        "target_roi": "5.10",
        "spend": "0.91",
        "net_gmv": "0.00",
        "actual_roi": "0.00",
        "net_orders": 0,
    }
    data.update(overrides)
    return data


def _whole_detail_data(**overrides):
    """构造真实全店托管明细形状：花费与净实际投产比允许为 null。"""

    data = {
        "goods_id": "1046132329112",
        "promotion_status": "推广中",
        "daily_budget": "200.00",
        "target_roi": "7.80",
        "spend": None,
        "net_gmv": "0.00",
        "actual_roi": None,
        "net_orders": 0,
    }
    data.update(overrides)
    return data


def _whole_summary_data(**overrides):
    data = {
        "shop_id": "SHOP_ID",
        "mall_id": "109517259",
        "plan_id": "7309907830",
        "daily_budget": "200.00",
        "target_roi": "7.84",
        "spend": "4.36",
        "net_gmv": "34.40",
        "actual_roi": "7.89",
        "net_orders": 3,
    }
    data.update(overrides)
    return data


def test_validate_record_accepts_known_type() -> None:
    record = ProfitRecord(
        data_type="stable_cost_detail",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "goods_id": "1046132329112"},
        business_date=date(2026, 12, 26),
        data=_stable_data(),
    )
    validate_record(record)


def test_validate_record_accepts_whole_shop_detail_with_null_optional_metrics() -> None:
    """真实全店托管明细中的花费/净实际投产比可以为 null，不能误判为脏数据。"""

    record = ProfitRecord(
        data_type="whole_shop_detail",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "goods_id": "1046132329112"},
        business_date=date(2026, 12, 27),
        data=_whole_detail_data(),
    )
    validate_record(record)


@pytest.mark.parametrize(
    "field,value",
    [("net_gmv", "NaN"), ("net_orders", -1), ("net_orders", 1.5), ("spend", "Infinity")],
)
def test_validate_record_rejects_invalid_whole_shop_detail_metrics(field, value) -> None:
    """全店托管明细可选指标一旦非空也必须有限，净成交笔数必须是非负整数。"""

    record = ProfitRecord(
        data_type="whole_shop_detail",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "goods_id": "1046132329112"},
        business_date=date(2026, 12, 27),
        data=_whole_detail_data(**{field: value}),
    )
    with pytest.raises(ValueError):
        validate_record(record)


def test_validate_record_accepts_whole_shop_summary() -> None:
    record = ProfitRecord(
        data_type="whole_shop_summary",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "plan_id": "7309907830"},
        business_date=date(2026, 12, 27),
        data=_whole_summary_data(),
    )
    validate_record(record)


@pytest.mark.parametrize(
    "field,value",
    [("spend", "NaN"), ("daily_budget", None), ("actual_roi", "Infinity"), ("net_orders", -1)],
)
def test_validate_record_rejects_invalid_whole_shop_summary(field, value) -> None:
    record = ProfitRecord(
        data_type="whole_shop_summary",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "plan_id": "7309907830"},
        business_date=date(2026, 12, 27),
        data=_whole_summary_data(**{field: value}),
    )
    with pytest.raises(ValueError):
        validate_record(record)


def test_validate_record_rejects_product_stat_date_mismatch() -> None:
    """响应统计日期和任务业务日期不一致时拒绝写入，避免快照串日。"""

    record = ProfitRecord(
        data_type="product_summary",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "goods_id": "1046132329112"},
        business_date=date(2026, 12, 27),
        schema_version=2,
        data={
            "shop_id": "SHOP_ID",
            "goods_id": "1046132329112",
            "stat_date": "2026-12-26",
            "new_goods_visitors": "1,234",
            "conversion_rate": "12.35%",
        },
    )
    with pytest.raises(ValueError, match="不一致") as exc_info:
        validate_record(record)
    # 错误日志必须同时给出平台返回日和请求日，否则线上只能看到笼统的“不一致”。
    assert "平台返回 '2026-12-26'" in str(exc_info.value)
    assert "任务请求 '2026-12-27'" in str(exc_info.value)


def test_validate_record_rejects_unknown_type() -> None:
    record = ProfitRecord(
        data_type="unknown",
        scope_key="SHOP_ID",
        business_key="KEY",
        business_date=date.today(),
        data={},
    )
    with pytest.raises(ValueError):
        validate_record(record)


def test_validate_record_rejects_missing_required_field() -> None:
    data = _stable_data()
    data.pop("actual_roi")
    record = ProfitRecord(
        data_type="stable_cost_detail",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "goods_id": "1046132329112"},
        business_date=date(2026, 12, 26),
        data=data,
    )
    with pytest.raises(ValueError, match="缺少字段"):
        validate_record(record)


@pytest.mark.parametrize("field,value", [("spend", "NaN"), ("target_roi", "Infinity"), ("net_orders", 1.5)])
def test_validate_record_rejects_invalid_numbers(field, value) -> None:
    record = ProfitRecord(
        data_type="stable_cost_detail",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "goods_id": "1046132329112"},
        business_date=date(2026, 12, 26),
        data=_stable_data(**{field: value}),
    )
    with pytest.raises(ValueError):
        validate_record(record)


def test_empty_dispatch_is_idle_success() -> None:
    result = run_collection_job({"_worker_device_id": "local-pdd-crawler"})
    assert result["ok"] is True
    assert result["status"] == "idle"


def test_dry_run_with_config_succeeds() -> None:
    result = run_collection_job(
        {"shop_id": "SHOP_ID", "business_date": "2026-12-26", "dry_run": True}
    )
    assert result["ok"] is True
    assert result["status"] == "dry_run"
    assert result["records"] == 0
    assert result["scopes"] == ["stable_cost", "whole_shop", "product"]
