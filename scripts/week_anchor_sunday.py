"""按「周一～周日」一周，计算 week 接口用的周日锚点（YYYYMMDD）。

实测（rootKeyListByDy，datesType=week）
--------------------------------------
传入 ``date=20261108`` 时，响应里：
  minMonth = 2026-11-02（周一）
  maxMonth = 2026-11-08（周日）
因此一周 = **周一～周日**，``date`` 填的是该周的**周日（终点 / maxMonth）**，
不是周日～周六的起点。

「两周前」默认算法
----------------
1. 先求「今天所在周」的周日（本周终点）
2. 再减 ``weeks_ago * 7`` 天 → 那一周的周日

例（今天 = 2026-11-20 周五）
----------------------------
- 本周：20261116（一）～ 20261122（日）→ 本周周日 20261122
- 两周前：20261102（一）～ 20261108（日）→ 锚点 **20261108**

用法::

    python scripts/week_anchor_sunday.py
    python scripts/week_anchor_sunday.py --today 2026-11-20
    python scripts/week_anchor_sunday.py --weeks-ago 1
"""

from __future__ import annotations

# argparse：命令行参数。
import argparse

# datetime：日历。weekday()：周一=0 … 周日=6，正好对齐「周一～周日」周。
from datetime import date, datetime, timedelta

# sys：说明信息打到 stderr，stdout 只留 YYYYMMDD 方便管道。
import sys


def sunday_end_of_week(day: date) -> date:
    """返回 ``day`` 所在周（周一～周日）的那个周日（周终点）。

    与接口 maxMonth 对齐：date 参数应传这个周日。
    """
    # 距离本周日还有几天：周一→6 … 周六→1，周日→0
    days_until_sunday = 6 - day.weekday()
    return day + timedelta(days=days_until_sunday)


def weeks_ago_sunday(today: date | None = None, *, weeks_ago: int = 2) -> date:
    """以今天为基准，取「N 周前」那一周的周日（week 锚点）。

    默认 weeks_ago=2 → 两周前那周的周日（近两周场景常用）。
    """
    if weeks_ago < 0:
        raise ValueError("weeks_ago 不能为负数")
    base = today if today is not None else date.today()
    this_sunday = sunday_end_of_week(base)
    return this_sunday - timedelta(days=7 * weeks_ago)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="计算 week 周期周日锚点（周一～周日的周日；默认两周前）"
    )
    parser.add_argument(
        "--today",
        default=None,
        help="基准日 YYYY-MM-DD 或 YYYYMMDD；默认系统今天",
    )
    parser.add_argument(
        "--weeks-ago",
        type=int,
        default=2,
        help="往前推几周（默认 2）",
    )
    args = parser.parse_args(argv)

    if args.today:
        raw = args.today.strip().replace("-", "")
        if len(raw) != 8:
            print(f"无效 --today: {args.today!r}", file=sys.stderr)
            return 1
        today = datetime.strptime(raw, "%Y%m%d").date()
    else:
        today = date.today()

    anchor = weeks_ago_sunday(today, weeks_ago=args.weeks_ago)
    this_sun = sunday_end_of_week(today)
    week_start = anchor - timedelta(days=6)  # 周一

    print(anchor.strftime("%Y%m%d"))
    print(
        f"# today={today.isoformat()}({today.strftime('%a')}) "
        f"this_sunday={this_sun.strftime('%Y%m%d')} "
        f"anchor_week={week_start.strftime('%Y%m%d')}(Mon)"
        f"~{anchor.strftime('%Y%m%d')}(Sun) "
        f"weeks_ago={args.weeks_ago}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
