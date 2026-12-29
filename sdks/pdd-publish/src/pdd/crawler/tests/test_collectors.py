"""采集器离线测试：使用真实抓包和构造分页验证字段映射/分页过滤。"""

# json：标准库读取离线抓包。
import json
# decimal：标准库校验各行净交易额之和与汇总一致。
from decimal import Decimal
# pathlib：标准库定位抓包目录。
from pathlib import Path
from typing import Any, Dict

import pytest

from pdd.crawler.profit_crawler.collectors import (
    MARKETING_BASE,
    PLAN_INFO_URL,
    PROMOTION_LIST_URL,
    PROMOTION_REFERER,
    RANGE_REPORT_URL,
    StableCostCollector,
    WholeShopCollector,
)
from pdd.crawler.profit_crawler.models import CollectionTask

EXPORTS = Path(__file__).resolve().parents[1] / "exports"
PROMOTION_DIR = EXPORTS / "yingxiao_promotion_2026-12-27_084146"
HOSTING_DIR = EXPORTS / "yingxiao_hosting_2026-12-27_085054"


def _task(scopes, mall_id=""):
    from datetime import date

    return CollectionTask(
        shop_id="SHOP_001",
        business_date=date(2026, 12, 27),
        scopes=scopes,
        mall_id=mall_id,
    )


def _row(goods_id: str, scene: int, *, orders: int = 1) -> Dict[str, Any]:
    return {
        "goodsId": int(goods_id),
        "adId": 1000 + int(goods_id),
        "planId": 2000 + int(goods_id),
        "adStatus": 1,
        "scenesMode": scene,
        "mallId": 109517259,
        "goodsInfo": {"goodsId": int(goods_id), "goodsName": f"商品{goods_id}"},
        "adGroupInfo": {"groupId": 0, "groupName": "未分组推广"},
        "maxCost": {"unit": "YUAN", "value": "50.00", "unitCode": 1},
        "targetRoi": {"unit": "PER_ONE", "value": "4.20", "unitCode": 1},
        "reportInfo": {
            "spend": {"unit": "YUAN", "value": "3.50", "unitCode": 1},
            "netGmv": {"unit": "YUAN", "value": "12.80", "unitCode": 1},
            "orderSpendNetRoi": {"unit": "PER_ONE", "value": "3.66", "unitCode": 1},
            "netOrderNum": orders,
            "click": 5,
        },
    }


def test_stable_cost_real_capture_mapping() -> None:
    """真实稳定成本抓包 10 行应完整映射八个必需字段并保留全量指标。"""

    capture_path = PROMOTION_DIR / "raw" / "promotion_list_today.json"
    if not capture_path.exists():
        pytest.skip("本地真实抓包样例不存在")
    payload = json.loads(capture_path.read_text(encoding="utf-8"))
    seen_bodies = []

    def fake_request(endpoint, body):
        seen_bodies.append((endpoint, body))
        return payload

    records = StableCostCollector(request=fake_request, page_size=10).collect(_task(["stable_cost"]))
    assert len(records) == 10
    assert seen_bodies[0][0] == PROMOTION_LIST_URL
    body = seen_bodies[0][1]
    assert body["beginDate"] == body["endDate"] == "2026-12-27"
    assert body["pageNumber"] == 1
    assert body["scenesMode"] == 1
    first = records[0]
    assert first.data_type == "stable_cost_detail"
    assert first.business_key == {"shop_id": "SHOP_001", "goods_id": "1046132329112"}
    data = first.data
    assert data["promotion_status"] == "推广中"
    assert data["promotion_status_code"] == 1
    assert data["daily_budget"] == "110.00"
    assert data["target_roi"] == "5.10"
    assert data["spend"] == "0.91"
    assert data["net_gmv"] == "0.00"
    assert data["actual_roi"] == "0.00"
    assert data["net_orders"] == 0
    assert data["metrics"]["orderSpendNetRoi"] == "0.00"
    assert data["metrics"]["netOrderNum"] == 0
    assert data["raw"]["scenesMode"] == 1
    summary = payload["result"]["sumReportInfo"]
    assert sum((Decimal(item.data["net_gmv"]) for item in records), Decimal("0")) == Decimal(
        summary["netGmv"]["value"]
    )
    # 至少应有一条非零成交，避免把总计误映射成单行指标。
    assert any(item.data["net_orders"] and item.data["net_gmv"] != "0.00" for item in records)


def test_marketing_request_headers_override_anti_defaults() -> None:
    """真实 PddClient 合并请求头后，营销接口应携带 yingxiao 同源来源。

    复现线上组合：登录和 anti-content 均正常，但本地生成器把 Referer 记为
    mms 类目页、PddClient 默认 Origin 也是 mms。业务层传入的 headers 必须在
    anti 默认头之后生效，否则首个营销列表请求会收到 HTTP 403。
    """

    from pdd.anti_content import AntiContent
    from pdd.client import PddClient

    capture_path = PROMOTION_DIR / "raw" / "promotion_list_today.json"
    if not capture_path.exists():
        pytest.skip("本地真实抓包样例不存在")
    payload = json.loads(capture_path.read_text(encoding="utf-8"))
    captured = {}

    class FakeResponse:
        status_code = 200
        reason = "OK"
        headers = {"content-type": "application/json"}

        def json(self):
            return payload

    def fake_session_request(method, url, **kwargs):
        captured.update(method=method, url=url, headers=dict(kwargs["headers"]))
        return FakeResponse()

    client = PddClient(min_interval_ms=0, auto_persist=False)
    # 对齐真实 ensure_anti() 注入的配对头：默认值故意指向 mms，验证会被覆盖。
    client.apply_anti_content(
        AntiContent(
            value="synthetic-anti-content",
            visit_time="",
            referer="https://mms.pinduoduo.com/goods/category?id=1",
            source="generator",
            extra_headers={"user-agent": "synthetic-generator-ua"},
        )
    )
    client.session.request = fake_session_request

    records = StableCostCollector(client=client, page_size=10).collect(_task(["stable_cost"]))

    assert len(records) == 10
    assert captured["method"] == "POST"
    assert captured["url"] == PROMOTION_LIST_URL
    headers = captured["headers"]
    assert headers["origin"] == MARKETING_BASE
    assert headers["referer"] == PROMOTION_REFERER
    assert headers["anti-content"] == "synthetic-anti-content"
    assert headers["user-agent"] == "synthetic-generator-ua"


def test_stable_cost_pagination_and_scene_filter() -> None:
    pages = {
        1: {"result": {"totalAdNum": 4, "adInfos": [_row("101", 1), _row("901", 3)]}},
        2: {"result": {"totalAdNum": 4, "adInfos": [_row("102", 1), _row("902", 3)]}},
    }
    requested_pages = []

    def fake_request(endpoint, body):
        page = body["pageNumber"]
        requested_pages.append(page)
        return pages.get(page, {"result": {"totalAdNum": 4, "adInfos": []}})

    collector = StableCostCollector(request=fake_request, page_size=2)
    records = collector.collect(_task(["stable_cost"]))
    assert requested_pages == [1, 2]
    assert [item.data["goods_id"] for item in records] == ["101", "102"]
    assert all(item.data["metrics"]["click"] == 5 for item in records)


def test_stable_cost_rejects_missing_total_marker() -> None:
    """缺少 totalAdNum 时不能凭短页猜末页，必须拒绝不完整结果。"""

    def fake_request(endpoint, body):
        return {"result": {"adInfos": [_row("101", 1)]}}

    with pytest.raises(RuntimeError, match="缺少 totalAdNum"):
        StableCostCollector(request=fake_request, page_size=2).collect(_task(["stable_cost"]))


def test_stable_cost_rejects_short_page_before_total_is_fully_fetched() -> None:
    """平台称有 4 条，却在第 1 页只返回 1 条时应报条数不一致，而不是正常结束。"""

    requested_pages = []

    def fake_request(endpoint, body):
        requested_pages.append(body["pageNumber"])
        return {"result": {"totalAdNum": 4, "adInfos": [_row("101", 1)]}}

    with pytest.raises(RuntimeError, match="商品营销分页条数与 totalAdNum 不一致"):
        StableCostCollector(request=fake_request, page_size=2).collect(_task(["stable_cost"]))
    assert requested_pages == [1]


def test_stable_cost_rejects_page_count_mismatch_even_when_row_count_matches() -> None:
    """单页异常返回 4 条且正好等于总数时，仍须识别应有 2 页却只采到 1 页。"""

    requested_pages = []

    def fake_request(endpoint, body):
        requested_pages.append(body["pageNumber"])
        rows = [_row(str(goods_id), 1) for goods_id in range(101, 105)]
        return {"result": {"totalAdNum": 4, "adInfos": rows}}

    with pytest.raises(RuntimeError, match="商品营销分页页数与 totalAdNum 不一致"):
        StableCostCollector(request=fake_request, page_size=2).collect(_task(["stable_cost"]))
    assert requested_pages == [1]


def test_whole_shop_real_capture_summary_and_detail() -> None:
    """使用全店托管三页抓包 + 计划信息 + 报表汇总做端到端离线归一化。"""

    list_files = [HOSTING_DIR / "raw" / f"hosting_products_p{i}.json" for i in (1, 2, 3)]
    plan_file = HOSTING_DIR / "raw" / "hosting_plan_info.json"
    report_file = HOSTING_DIR / "raw" / "hosting_report_today.json"
    if not all(path.exists() for path in [*list_files, plan_file, report_file]):
        pytest.skip("本地全店托管抓包样例不存在")
    page_payloads = {1: json.loads(list_files[0].read_text(encoding="utf-8")),
                     2: json.loads(list_files[1].read_text(encoding="utf-8")),
                     3: json.loads(list_files[2].read_text(encoding="utf-8"))}
    plan_payload = json.loads(plan_file.read_text(encoding="utf-8"))
    report_payload = json.loads(report_file.read_text(encoding="utf-8"))
    seen = []

    def fake_request(endpoint, body):
        seen.append((endpoint, body))
        if endpoint == PROMOTION_LIST_URL:
            return page_payloads[body["pageNumber"]]
        if endpoint == PLAN_INFO_URL:
            return plan_payload
        if endpoint == RANGE_REPORT_URL:
            assert body["entityId"] == 109517259
            assert body["scenesModes"] == [3]
            assert body["blockTypes"] == [10]
            return report_payload
        raise AssertionError(f"未预期 endpoint: {endpoint}")

    records = WholeShopCollector(request=fake_request, page_size=50, end_day_hour=8).collect(
        _task(["whole_shop"])
    )
    summaries = [item for item in records if item.data_type == "whole_shop_summary"]
    details = [item for item in records if item.data_type == "whole_shop_detail"]
    assert len(summaries) == 1
    assert len(details) == 103
    summary = summaries[0].data
    assert summary["mall_id"] == "109517259"
    assert summary["plan_id"] == "7309907830"
    assert summary["daily_budget"] == "200.00"
    assert summary["target_roi"] == "7.84"
    assert summary["spend"] == "4.36"
    assert summary["net_gmv"] == "34.40"
    assert summary["actual_roi"] == "7.89"
    assert summary["net_orders"] == 3
    # 50+50+3 页，第三页不足一页结束；列表请求共 3 次。
    assert [body["pageNumber"] for endpoint, body in seen if endpoint == PROMOTION_LIST_URL] == [1, 2, 3]
    assert all(item.data["goods_id"] for item in details)
    assert all(item.business_key["goods_id"] for item in details)
    assert len({item.data["goods_id"] for item in details}) == 103


def test_whole_shop_detail_only_skips_plan_and_report_requests() -> None:
    """每日明细单元只采商品分页，不应再顺带请求计划信息和区间报表。"""

    calls = []

    def fake_request(endpoint, body):
        calls.append((endpoint, body))
        if endpoint == PROMOTION_LIST_URL:
            return {"result": {"totalAdNum": 1, "adInfos": [_row("101", 3)]}}
        raise AssertionError(f"明细单元不应请求: {endpoint}")

    collector = WholeShopCollector(request=fake_request, page_size=10, end_day_hour=8)
    records = collector.collect(
        _task(["whole_shop"]),
        data_types={"whole_shop_detail"},
    )

    assert [record.data_type for record in records] == ["whole_shop_detail"]
    assert [endpoint for endpoint, _ in calls] == [PROMOTION_LIST_URL]
    assert calls[0][1]["scenesMode"] == 3


def test_whole_shop_summary_only_with_mall_id_skips_product_list() -> None:
    """汇总单元已有配置 mall_id 时直接采计划和报表，省去全量商品分页。"""

    calls = []

    def fake_request(endpoint, body):
        calls.append((endpoint, body))
        if endpoint == PLAN_INFO_URL:
            return {
                "result": {
                    "planInfo": {
                        "planId": 7309907830,
                        "originMaxCost": {"unit": "YUAN", "value": "200.00"},
                        "planTargetRoi": {"unit": "PER_ONE", "value": "7.84"},
                    }
                }
            }
        if endpoint == RANGE_REPORT_URL:
            return {
                "result": {
                    "sumReport": {
                        "spend": {"unit": "YUAN", "value": "4.36"},
                        "netGmv": {"unit": "YUAN", "value": "34.40"},
                        "orderSpendNetRoi": {"unit": "PER_ONE", "value": "7.89"},
                        "netOrderNum": 3,
                    }
                }
            }
        raise AssertionError(f"汇总单元不应请求: {endpoint}")

    collector = WholeShopCollector(request=fake_request, page_size=50, end_day_hour=8)
    records = collector.collect(
        _task(["whole_shop"], mall_id="109517259"),
        data_types={"whole_shop_summary"},
    )

    assert [record.data_type for record in records] == ["whole_shop_summary"]
    assert [endpoint for endpoint, _ in calls] == [PLAN_INFO_URL, RANGE_REPORT_URL]
    data = records[0].data
    assert data["mall_id"] == "109517259"
    assert data["daily_budget"] == "200.00"
    assert data["net_gmv"] == "34.40"
    assert data["net_orders"] == 3


def test_whole_shop_summary_only_without_mall_id_falls_back_to_list_request() -> None:
    """未提供 mall_id 时汇总仍必须从商品列表行推导，否则无法确定报表实体。"""

    calls = []

    def fake_request(endpoint, body):
        calls.append(endpoint)
        if endpoint == PROMOTION_LIST_URL:
            return {"result": {"totalAdNum": 1, "adInfos": [_row("101", 3)]}}
        if endpoint == PLAN_INFO_URL:
            return {
                "result": {
                    "planInfo": {
                        "planId": 7309907830,
                        "originMaxCost": {"value": "200.00"},
                        "planTargetRoi": {"value": "7.84"},
                    }
                }
            }
        if endpoint == RANGE_REPORT_URL:
            return {
                "result": {
                    "sumReport": {
                        "spend": {"value": "4.36"},
                        "netGmv": {"value": "34.40"},
                        "orderSpendNetRoi": {"value": "7.89"},
                        "netOrderNum": 3,
                    }
                }
            }
        raise AssertionError(endpoint)

    collector = WholeShopCollector(request=fake_request, page_size=10, end_day_hour=8)
    records = collector.collect(
        _task(["whole_shop"]),
        data_types={"whole_shop_summary"},
    )

    assert [record.data_type for record in records] == ["whole_shop_summary"]
    assert calls == [PROMOTION_LIST_URL, PLAN_INFO_URL, RANGE_REPORT_URL]
    assert records[0].data["mall_id"] == "109517259"


def test_whole_shop_summary_historical_day_uses_full_day_end_hour() -> None:
    """历史业务日不能传非法小时 24，否则平台的区间报表接口会返回 HTTP 500。"""

    from datetime import date

    report_bodies = []

    def fake_request(endpoint, body):
        if endpoint == PLAN_INFO_URL:
            return {"result": {"planInfo": {"planId": 7309907830}}}
        if endpoint == RANGE_REPORT_URL:
            report_bodies.append(dict(body))
            return {"result": {"sumReport": {"netOrderNum": 0}}}
        raise AssertionError(endpoint)

    task = CollectionTask(
        shop_id="SHOP_001",
        business_date=date(2026, 12, 28),
        scopes=["whole_shop"],
        mall_id="109517259",
    )
    WholeShopCollector(request=fake_request).collect(
        task,
        data_types={"whole_shop_summary"},
    )

    assert len(report_bodies) == 1
    assert report_bodies[0]["endDayHour"] == 23
    assert report_bodies[0]["startDate"] == report_bodies[0]["endDate"] == "2026-12-28"


@pytest.mark.parametrize("bad_hour", [-1, 24, 25])
def test_whole_shop_rejects_invalid_explicit_end_day_hour(bad_hour: int) -> None:
    """调用方显式传入非法小时时应在发起请求前失败，不能把错误参数带到平台。"""

    with pytest.raises(ValueError, match=r"0\.\.23"):
        WholeShopCollector(request=lambda *_: {}, end_day_hour=bad_hour)


# 商品总成交接口已确认，相关字段映射、动态字体、分页与失败路径测试
# 见 tests/test_product_collector.py。
