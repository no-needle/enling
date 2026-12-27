"""利润字段模型与任务注册冒烟测试。"""

from datetime import date

import pytest

from profit_crawler.job import run_collection_job
from profit_crawler.models import ProfitRecord, validate_record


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


def test_validate_record_accepts_known_type() -> None:
    record = ProfitRecord(
        data_type="stable_cost_detail",
        scope_key="SHOP_ID",
        business_key={"shop_id": "SHOP_ID", "goods_id": "1046132329112"},
        business_date=date(2026, 12, 26),
        data=_stable_data(),
    )
    validate_record(record)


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
