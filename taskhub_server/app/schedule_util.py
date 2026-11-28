# -*- coding: utf-8 -*-
"""调度时间计算：立即 / 定点一次 / 简易 cron（5 段）。

知识点
------
- 不引入 croniter，用标准库解析常见 5 段 cron（分 时 日 月 周）。
- 字段支持 ``*``、数字、逗号列表、``*/n`` 步长；足够后台「定时计划」演示。
"""

from __future__ import annotations

# datetime：下次触发。
from datetime import datetime, timedelta, timezone

# re：拆 cron 字段。
import re


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso(text: str) -> datetime:
    """解析 ISO 时间；无时区则按 UTC。"""
    raw = (text or "").strip()
    if not raw:
        raise ValueError("时间为空")
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _match_field(field: str, value: int, *, min_v: int, max_v: int) -> bool:
    field = field.strip()
    if field == "*":
        return True
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("*/"):
            step = int(part[2:])
            if step <= 0:
                return False
            if (value - min_v) % step == 0:
                return True
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            if lo <= value <= hi:
                return True
            continue
        if int(part) == value:
            return True
    return False


def cron_matches(expr: str, dt: datetime) -> bool:
    """判断 ``dt``（UTC）是否命中 5 段 cron。"""
    parts = re.split(r"\s+", (expr or "").strip())
    if len(parts) != 5:
        raise ValueError("cron 须为 5 段：分 时 日 月 周")
    minute, hour, dom, month, dow = parts
    # cron 周：0=周日 … 6=周六；Python weekday：0=周一 … 6=周日
    py_dow = (dt.weekday() + 1) % 7
    return (
        _match_field(minute, dt.minute, min_v=0, max_v=59)
        and _match_field(hour, dt.hour, min_v=0, max_v=23)
        and _match_field(dom, dt.day, min_v=1, max_v=31)
        and _match_field(month, dt.month, min_v=1, max_v=12)
        and _match_field(dow, py_dow, min_v=0, max_v=6)
    )


def next_cron_after(expr: str, after: datetime | None = None) -> datetime:
    """从 after 下一分钟起，最多向前扫 8 天找下次命中。"""
    base = (after or utc_now()).astimezone(timezone.utc)
    cursor = base.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(60 * 24 * 8):
        if cron_matches(expr, cursor):
            return cursor
        cursor += timedelta(minutes=1)
    raise ValueError(f"8 天内找不到 cron 下次时间: {expr!r}")


def resolve_initial_schedule(
    schedule_type: str,
    schedule_expr: str = "",
) -> tuple[str, str | None]:
    """返回 ``(初始状态, next_run_at_iso|None)``。

    - immediate → 排队中
    - once_at → 计划中 + 指定时间
    - cron → 计划中 + 下次 cron
    """
    kind = (schedule_type or "immediate").strip().lower()
    if kind in ("immediate", "now", "立即"):
        return "排队中", format_iso(utc_now())
    if kind in ("once_at", "at", "定点", "once"):
        dt = parse_iso(schedule_expr)
        now = utc_now()
        if dt <= now:
            return "排队中", format_iso(dt)
        return "计划中", format_iso(dt)
    if kind in ("cron", "crontab"):
        nxt = next_cron_after(schedule_expr, utc_now())
        return "计划中", format_iso(nxt)
    raise ValueError(
        f"未知 schedule_type={schedule_type!r}；支持 immediate / once_at / cron"
    )
