# -*- coding: utf-8 -*-
"""诊断 + 修复「上架任务默认只存草稿」的问题。

根因有两条：
1. ``apps`` 表的 ``default_payload`` 里残留 ``do_submit: false``，
   新建任务时被原样带进 payload；
2. 已经建好的 ``dispatch_tasks`` 里显式写着 ``do_submit: false``，
   即使代码默认改成 True，这些老任务重跑还是只存草稿。

本脚本：先报告现状，加 ``--fix`` 才动手（改为直接上架）。
"""

import argparse
import json
import sqlite3

DB = "taskhub_server/data/hub.db"


def main() -> int:
    parser = argparse.ArgumentParser(description="诊断/修复上架任务的 do_submit")
    parser.add_argument("--fix", action="store_true", help="真的改库（默认只报告）")
    args = parser.parse_args()

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row

    print("=" * 66)
    print("一、应用默认 payload")
    print("=" * 66)
    apps_to_fix: list[str] = []
    for r in con.execute("select job_name, default_payload_json from apps"):
        job = r["job_name"]
        payload = json.loads(r["default_payload_json"] or "{}")
        flag = payload.get("do_submit", "<缺省>")
        mark = ""
        if payload.get("do_submit") is False:
            mark = "  ← 会导致只存草稿"
            apps_to_fix.append(job)
        print("  %-18s do_submit=%r%s" % (job, flag, mark))

    print()
    print("=" * 66)
    print("二、已建任务里显式写了 do_submit")
    print("=" * 66)
    tasks_to_fix: list[tuple[int, str]] = []
    rows = con.execute(
        "select id, job, status, payload_json from dispatch_tasks "
        "where payload_json like '%do_submit%' order by id"
    ).fetchall()
    if not rows:
        print("  （没有）")
    for r in rows:
        payload = json.loads(r["payload_json"] or "{}")
        flag = payload.get("do_submit")
        mark = ""
        if flag is False:
            mark = "  ← 只存草稿"
            tasks_to_fix.append((r["id"], r["job"]))
        print("  id=%-4s job=%-16s status=%-6s do_submit=%r%s"
              % (r["id"], r["job"], r["status"], flag, mark))

    print()
    print("=" * 66)
    print("三、计划动作")
    print("=" * 66)
    if not apps_to_fix and not tasks_to_fix:
        print("  无需修改：所有地方缺省或为 True，跑起来就是正式上架")
        return 0
    for job in apps_to_fix:
        print("  应用 %-16s 的 default_payload 删掉 do_submit" % job)
    for tid, job in tasks_to_fix:
        print("  任务 id=%-4s (%s) 的 do_submit 由 false 改为 true" % (tid, job))

    if not args.fix:
        print()
        print("  这是 dry-run。加 --fix 执行上面的改动。")
        return 0

    print()
    print("=" * 66)
    print("四、执行")
    print("=" * 66)
    for job in apps_to_fix:
        row = con.execute(
            "select default_payload_json from apps where job_name=?", (job,)
        ).fetchone()
        payload = json.loads(row["default_payload_json"] or "{}")
        payload.pop("do_submit", None)
        payload.pop("force_republish", None)
        con.execute(
            "update apps set default_payload_json=? where job_name=?",
            (json.dumps(payload, ensure_ascii=False), job),
        )
        print("  已清理应用 %-16s 的 default_payload" % job)

    for tid, job in tasks_to_fix:
        row = con.execute(
            "select payload_json from dispatch_tasks where id=?", (tid,)
        ).fetchone()
        payload = json.loads(row["payload_json"] or "{}")
        payload["do_submit"] = True
        con.execute(
            "update dispatch_tasks set payload_json=? where id=?",
            (json.dumps(payload, ensure_ascii=False), tid),
        )
        print("  已把任务 id=%-4s (%s) 的 do_submit 改为 true" % (tid, job))

    con.commit()
    print()
    print("  完成。重跑这些任务就是正式上架。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
