"""统一日报与 BI 同步的飞书字段解析，避免跨平台加载采集任务。"""

# datetime 按北京时间计算飞书毫秒时间戳，避免受设备时区影响。
from datetime import date, datetime, time as datetime_time, timedelta, timezone
# Mapping 用于判断飞书富文本对象，Any 兼容多种字段类型。
from typing import Any, Mapping

CHINA_TZ = timezone(timedelta(hours=8))


def date_to_ms(day: str) -> int:
    """把 YYYY-MM-DD 转成中国时区当日零点的毫秒时间，供飞书日期字段使用。"""

    parsed = date.fromisoformat(str(day))
    local_midnight = datetime.combine(parsed, datetime_time.min, tzinfo=CHINA_TZ)
    return int(local_midnight.timestamp() * 1000)


def plain_text(value: Any) -> str:
    """归一化飞书文本/单选/富文本字段，返回去掉首尾空白的字符串。"""

    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value).strip()
    if isinstance(value, (list, tuple)):
        # 多选是字符串数组，用逗号分隔；富文本是包含 text 的字典数组，直接拼接。
        if all(isinstance(part, str) for part in value):
            return ",".join(part.strip() for part in value if part.strip())
        return "".join(plain_text(part) for part in value).strip()
    if isinstance(value, Mapping):
        for key in ("text", "name", "value"):
            if key in value:
                return plain_text(value[key])
    return str(value).strip()


def is_enabled(value: Any) -> bool:
    """兼容飞书复选框的布尔值和字符串写法。"""

    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}
