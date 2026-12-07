# -*- coding: utf-8 -*-
"""把 pdd 上架报告里的真实耗时按步骤摊开。

数据源有两处，两边都读：

1. ``pdd/.tmp/publish-*.json`` —— 报告 JSON，``steps`` 里带 ``elapsed_sec``；
2. ``logs/pdd_publish/*.log`` —— 运行日志，每行 ``步骤:xxx`` 带时间戳，
   报告缺项（比如中途失败没落盘）时用日志时间差反推。

用法::

    python scripts/pdd_timing.py              # 最近 5 份报告
    python scripts/pdd_timing.py -n 10        # 最近 10 份
    python scripts/pdd_timing.py --logs       # 改用日志时间差统计
"""

import argparse
import json
import pathlib
import re
import sys

REPORT_DIR = pathlib.Path("pdd/.tmp")
LOG_DIR = pathlib.Path("logs/pdd_publish")

# 日志里这些前缀的行代表一个阶段边界（时间戳是行首）
_STEP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+\w+\s+\[([^\]]+)\]\s+步骤:(\S+)")

# 只统计上架链路的 logger，scheduler 的心跳/轮询会污染时间差
_KEEP_LOGGERS = ("app.pdd.auto_run", "app.pdd_publish", "app.pdd.publish.pipeline",
                 "app.pdd.publish.feishu", "app.pdd.publish.commit")

# 这些「步骤」是 scheduler 的噪音，不是上架环节
_SKIP_STEPS = ("心跳已上报", "调度队列空", "会会话就绪")


def load_reports(limit: int) -> list[dict]:
    """读最近 N 份带 steps 的报告（按修改时间倒序）。"""
    out = []
    files = sorted(
        (p for p in REPORT_DIR.glob("*.json") if p.name.startswith(("publish-", "auto-"))),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for path in files[: limit * 4]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get("steps"):
            continue
        out.append({"path": path, "data": data})
        if len(out) >= limit:
            break
    return out


def print_report(entry: dict) -> None:
    """按步骤打印一份报告的耗时，标出最慢的那一步。"""
    path, data = entry["path"], entry["data"]
    steps = data.get("steps") or []
    total = data.get("elapsed_sec") or data.get("total_elapsed_sec") or 0
    print("=" * 74)
    print("%s" % path.name)
    print("  时间 %s   ok=%s   submitted=%s   总耗时 %s"
          % (data.get("finished_at") or data.get("started_at") or "-",
             data.get("ok"), data.get("submitted"),
             ("%.1fs" % total) if total else "-"))
    if data.get("goods_id"):
        print("  goods_id=%s  commit=%s" % (data.get("goods_id"), data.get("goods_commit_id") or "-"))
    print("-" * 74)

    timed = [(s.get("step") or "?", float(s.get("elapsed_sec") or 0), s) for s in steps]
    slowest = max(timed, key=lambda x: x[1])[1] if timed else 0
    for name, sec, s in timed:
        bar_len = 0 if slowest <= 0 else int(round(sec / slowest * 34))
        bar = "#" * bar_len
        note = ""
        if s.get("skipped"):
            note = " 跳过(%s)" % (s.get("reason") or "")
        elif s.get("result") is not None:
            note = " result=%s" % str(s.get("result"))[:40]
        share = ("%5.1f%%" % (sec / total * 100)) if total else "    -"
        print("  %-22s %7.1fs  %s  %s%s" % (name, sec, share, bar, note))
    if timed:
        print("-" * 74)
        print("  步骤合计 %.1fs" % sum(s for _, s, _ in timed))


def scan_logs(limit: int) -> None:
    """用日志时间戳统计：每两个「步骤:」之间算一段耗时。

    日志只有**秒级**精度（``%H:%M:%S``），所以结果有 ±1 秒误差；要精确值
    只能看 2026-12-07 之后的新报告（``_step`` 已改成自动记 ``elapsed_sec``）。

    两道过滤缺一不可：
    1. **只认上架链路的 logger**——scheduler 的「心跳已上报」「调度队列空」
       每 15~30 秒一条，混进来会把上架各步的耗时全算错；
    2. 同一秒内完成的相邻步骤合并（差 0 秒没有展示意义）。
    """
    files = sorted(LOG_DIR.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    if not files:
        print("没有日志文件: %s" % LOG_DIR)
        return
    for path in files:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        marks = []
        for line in lines:
            m = _STEP_RE.match(line)
            if not m:
                continue
            if m.group(2) not in _KEEP_LOGGERS:
                continue
            if m.group(3) in _SKIP_STEPS or m.group(3).startswith("心跳"):
                continue
            from datetime import datetime
            try:
                ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            marks.append((ts, m.group(3), m.group(2), line))
        if len(marks) < 2:
            continue

        print("=" * 78)
        print(path.name)
        print("-" * 78)
        total = (marks[-1][0] - marks[0][0]).total_seconds()
        rows = []
        for (t0, name, _lg, _l), (t1, _n2, _lg2, _l2) in zip(marks, marks[1:]):
            gap = (t1 - t0).total_seconds()
            rows.append((name, gap))
        slowest = max((g for _, g in rows), default=0)
        for name, gap in rows:
            if gap <= 0 and slowest > 0:
                continue  # 同秒完成的不占篇幅
            bar = "" if slowest <= 0 else "#" * int(round(gap / slowest * 30))
            share = ("%5.1f%%" % (gap / total * 100)) if total else "    -"
            print("  %-26s %6.0fs  %s  %s" % (name[:26], gap, share, bar))
        print("-" * 78)
        print("  首末步骤跨度 %.0fs（%s → %s）  步骤数=%d"
              % (total, marks[0][0].strftime("%H:%M:%S"),
                 marks[-1][0].strftime("%H:%M:%S"), len(marks)))


def main() -> int:
    parser = argparse.ArgumentParser(description="pdd 上架各步骤真实耗时")
    parser.add_argument("-n", "--limit", type=int, default=5, help="看最近几份（默认 5）")
    parser.add_argument("--logs", action="store_true", help="改用日志时间差统计")
    args = parser.parse_args()

    if args.logs:
        scan_logs(args.limit)
        return 0

    entries = load_reports(args.limit)
    if not entries:
        print("没有找到带 steps 的报告，改用日志：")
        scan_logs(args.limit)
        return 0
    for entry in entries:
        print_report(entry)
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
