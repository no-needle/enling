"""采集快照交接协议。校验已保存的计划和执行回执，返回下游读取统一库所需的定位字段。

仅允许映射白名单中的字段。设备、账号、路由与同步任务名均不可由执行回执指定。
空快照同样需要触发下游清理旧数据，因此只判断明确的成功标志。
"""

from datetime import date  # 校验真实日历日期，并要求日期按 ISO 标准格式往返一致。


def _snapshot_payload(rule, row, body, result):
    """从计划快照生成定位参数，业务运行编号与调度任务编号分别保留。"""
    tid = row["task_id"]
    item = body.get("item")
    if not isinstance(item, dict):
        raise ValueError("采集单元缺少 item 上下文")
    shop_id = str(item.get("shop_id") or "").strip()
    if not shop_id or shop_id != str(row["shop_key"] or "").strip():
        raise ValueError("采集单元店铺与任务不一致")
    run_id = str(item.get("run_id") or "").strip()
    if not run_id:
        raise ValueError("采集单元缺少 run_id")
    run_date = str(item.get("run_date") or "").strip()
    try:
        parsed_day = date.fromisoformat(run_date)
    except ValueError:
        raise ValueError("采集单元 run_date 不是有效 YYYY-MM-DD 日期") from None
    if parsed_day.isoformat() != run_date:
        raise ValueError("采集单元 run_date 必须使用 YYYY-MM-DD")
    data_type = str(item.get("data_type") or "").strip()
    if data_type not in rule["data_types"]:
        raise ValueError("采集单元 data_type 无效")
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ValueError("采集回执未确认成功")
    # Worker 会回传单元定位字段。存在时必须与计划快照一致，避免落库结果属于别的
    # 店铺、日期或类型却触发当前单元同步。空快照的 status 可以是空数据，只看 ok。
    for key, expected in (
        ("shop_id", shop_id), ("shop_key", shop_id), ("run_id", run_id),
        ("run_date", run_date), ("data_type", data_type),
    ):
        actual = result.get(key)
        if actual is not None and str(actual).strip() != expected:
            raise ValueError(f"采集回执的 {key} 与任务不一致")

    payload = {
        "shop_id": shop_id,
        "shop_key": shop_id,
        "run_id": run_id,
        "run_date": parsed_day.isoformat(),
        "data_types": [data_type],
        "upstream_task_id": tid,
    }
    unit_key = item.get("unit_key")
    if isinstance(unit_key, str) and unit_key.strip():
        payload["unit_key"] = unit_key.strip()
    shop_name = item.get("shop_name")
    if isinstance(shop_name, str) and shop_name.strip():
        payload["shop_name"] = shop_name.strip()
    return payload
