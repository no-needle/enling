"""采集和下游读取使用同一北京时间日期窗口，防止跨午夜错取快照。"""

import os  # 从设备配置读取回溯天数。
from datetime import date, datetime, timedelta, timezone  # 按北京时间校验完整自然日。

_CN = timezone(timedelta(hours=8))


def _days(payload):
    today = datetime.now(_CN).date()
    start, end = payload.get("start_date"), payload.get("end_date")
    if bool(start) != bool(end):
        raise ValueError("请同时填写 start_date 和 end_date")
    first = date.fromisoformat(start) if start else today - timedelta(days=int(os.getenv("KWAI_LOOKBACK_DAYS", "2")))
    last = date.fromisoformat(end) if end else today - timedelta(days=1)
    if not first <= last < today:
        raise ValueError("日期区间必须有效且早于今天")
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]
