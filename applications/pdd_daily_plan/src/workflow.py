"""``pdd_daily_plan``：把飞书店铺配置展开为可独立重试的 恩零 单元清单。

计划任务只读飞书「店铺采集配置表」，不访问拼多多、不写采集库。它把一个店铺
选中的采集大范围拆成单数据类型单元：

- 稳定成本推广 → stable_cost_detail
- 全店托管 → whole_shop_summary + whole_shop_detail（两个独立单元）
- 商品总成交 → product_summary

BI利润目前没有对应采集链路，放入 ``skipped`` 明示，不能假装成已安排。
"""

# datetime：计算缺省业务日期并校验 YYYY-MM-DD。
from datetime import date, datetime, timedelta, timezone
# os：只在默认构造飞书客户端时读取环境变量。
import os
# typing：标准库类型标注。
from typing import Any, Dict, List, Mapping
# uuid：调用方未提供 run_id 时生成一次运行标识；正常 恩零 工作流会显式传入。
from uuid import uuid4

from pdd.crawler.profit_crawler._report_date import default_report_date, _effective_report_date
from domains.pdd_profit.daily_status import (
    DEFAULT_APP_TOKEN,
    DEFAULT_CONFIG_TABLE_ID,
    DATA_TYPE_SCOPE,
    SCOPE_DATA_TYPES,
    UNSUPPORTED_SCOPES,
    expected_data_types,
    is_enabled,
    make_unit_key,
    parse_scopes,
    plain_text,
)

JOB_NAME = "pdd_daily_plan"


def _fail(status: str, error: Any) -> Dict[str, Any]:
    message = str(error)[:800]
    return {
        "ok": False,
        "job": JOB_NAME,
        "status": status,
        "error": message,
        "report": {"ok": False, "block": [message]},
    }


def run_daily_plan(
    payload: Dict[str, Any] | None = None,
    *,
    client: Any | None = None,
    app_token: str | None = None,
    table_id: str | None = None,
    now: datetime | None = None,
) -> Dict[str, Any]:
    """读取配置并返回 ``{ok, run_id, run_date, items, skipped, summary}``。

    ``client`` 用于离线测试注入最小 list_records 替身；生产不传时延迟加载 pdd
    环境变量，避免仅导入本模块就要求飞书凭据存在。
    """

    data = dict(payload or {})
    # data_date 是来源统计日的新规范名；run_date 保留作旧任务 payload 兼容别名。
    # 两者同时出现时必须一致，防止计划结果被一个日期筛选、却被另一个日期采集。
    raw_data_date = str(data.get("data_date") or "").strip()
    raw_run_date = str(data.get("run_date") or "").strip()
    if raw_data_date and raw_run_date and raw_data_date != raw_run_date:
        return _fail("invalid_payload", "data_date 与 run_date 不一致")
    try:
        parsed_day = _effective_report_date(raw_data_date or raw_run_date, now=now)
    except ValueError:
        return _fail("invalid_payload", f"run_date 不是有效 ISO 日期: {raw_data_date or raw_run_date}")
    run_date = parsed_day.isoformat()
    run_id = str(data.get("run_id") or "").strip() or f"pdd-daily-{run_date}-{uuid4().hex[:12]}"

    try:
        if client is None:
            from taskhub_feishu.bitable import BitableClient

            app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
            app_secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
            if not app_id or not app_secret:
                return _fail("config_error", "缺少 FEISHU_APP_ID / FEISHU_APP_SECRET")
            client = BitableClient(app_id=app_id, app_secret=app_secret)
        app_token = app_token or os.getenv("PDD_DAILY_APP_TOKEN") or DEFAULT_APP_TOKEN
        table_id = table_id or os.getenv("PDD_DAILY_CONFIG_TABLE_ID") or DEFAULT_CONFIG_TABLE_ID
        rows = client.list_records(app_token, table_id, page_size=100, max_pages=None)
        if not isinstance(rows, list):
            return _fail("config_error", "店铺采集配置表返回格式错误")
    except Exception as exc:
        return _fail("config_error", f"读取店铺采集配置失败: {exc}")

    items: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    enabled_shops = 0
    seen_keys: set[str] = set()
    # 同一店铺若被重复配置，以列表中第一条启用行为准。不能把后一行的范围
    # 合并进来，否则“同一店铺 × 数据类型只产生一个单元”的去重结果会随
    # 重复行内容漂移，也会让 skipped 数量重复计数。
    seen_shops: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        fields = row.get("fields")
        if not isinstance(fields, Mapping) or not is_enabled(fields.get("是否启用")):
            continue
        shop_id = plain_text(fields.get("店铺ID"))
        if not shop_id:
            return _fail("invalid_config", f"启用配置行 {row.get('record_id', '?')} 缺少店铺ID")
        if shop_id in seen_shops:
            continue
        seen_shops.add(shop_id)
        enabled_shops += 1
        scopes = parse_scopes(fields.get("采集范围"))
        unknown = [scope for scope in scopes if scope not in SCOPE_DATA_TYPES and scope not in UNSUPPORTED_SCOPES]
        if unknown:
            return _fail("invalid_config", f"店铺 {shop_id} 含未知采集范围: {unknown}")
        for scope in scopes:
            if scope in UNSUPPORTED_SCOPES:
                skipped.append({
                    "shop_id": shop_id,
                    "data_type": "bi_profit",
                    "scope": scope,
                    "reason": "当前 pdd_crawler 没有 BI利润 数据采集器，未创建单元任务",
                })
        data_types = expected_data_types(scopes)
        shop_name = plain_text(fields.get("店铺名称"))
        mall_id = plain_text(fields.get("mall_id"))
        device_id = plain_text(fields.get("设备ID"))
        account_note = plain_text(fields.get("账号备注"))
        for data_type in data_types:
            unit_key = make_unit_key(run_id, shop_id, data_type)
            if unit_key in seen_keys:
                # 同一配置表出现重复店铺行时保持幂等，避免 恩零 拒绝重复 key。
                continue
            seen_keys.add(unit_key)
            items.append({
                "unit_key": unit_key,
                "run_id": run_id,
                "run_date": run_date,
                # 新字段明确语义：这是平台数据的统计日期，不是计划任务运行日期。
                "data_date": run_date,
                "shop_id": shop_id,
                # 恩零 账号/凭据挂接使用 shop_key；飞书店铺ID需与调度店铺键一致。
                "shop_key": shop_id,
                "shop_name": shop_name,
                "mall_id": mall_id,
                "data_type": data_type,
                "scope": DATA_TYPE_SCOPE[data_type],
                "device_id": device_id,
                # 备注仅随任务展示，不冒充 恩零 账号名；账号由调度端按店铺唯一账号绑定选择。
                "account_note": account_note,
                "config_record_id": str(row.get("record_id") or ""),
            })
    return {
        "ok": True,
        "job": JOB_NAME,
        "status": "planned",
        "run_id": run_id,
        "run_date": run_date,
        "data_date": run_date,
        "items": items,
        "skipped": skipped,
        "summary": {"enabled_shops": enabled_shops, "units": len(items), "skipped": len(skipped)},
    }
