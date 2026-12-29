"""统一计划和单次采集的统计日上限，避免读取尚未完整的当天数据。"""

# datetime 使用固定东八区，避免不同设备的系统时区改变统计日。
from typing import Any  # 任务日期允许空值或 ISO 字符串。
from datetime import date, datetime, timedelta, timezone


def default_report_date(now: datetime | None = None) -> date:
    """返回每日采集的默认来源统计日：北京时间今天减一天。

    ``now`` 仅用于离线测试跨日边界；不带时区的时间按已经换算到 UTC+8 处理，
    带其他时区的时间先换算到北京时间，避免服务器或 CI 的本地时区影响日期。
    """

    local_tz = timezone(timedelta(hours=8))
    local_now = now or datetime.now(local_tz)
    local_now = local_now.replace(tzinfo=local_tz) if local_now.tzinfo is None else local_now.astimezone(local_tz)
    return local_now.date() - timedelta(days=1)


def _effective_report_date(
    value: Any = None,
    *,
    now: datetime | None = None,
    latest: date | None = None,
) -> date:
    """把采集统计日收敛到「不晚于北京时间昨日」。

    为什么要收敛而不是只改缺省值：恩零 可能保留旧任务快照、重放历史
    payload，手工调用也可能把运行日误写成今天。日报的今日数据尚未结束，
    即使显式传入今天或未来日期，也只能统计完整的昨日；昨日以前的显式日期
    仍保留，供补采使用。``latest`` 供作业层兼容原有的 ``_report_date`` 时钟注入。
    """

    latest_day = latest or default_report_date(now)
    raw = str(value or "").strip()
    if not raw:
        return latest_day
    parsed = date.fromisoformat(raw)
    if parsed.isoformat() != raw:
        raise ValueError("日期必须使用 YYYY-MM-DD")
    return min(parsed, latest_day)
