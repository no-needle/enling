# -*- coding: utf-8 -*-
"""本地联调：上游飞书准备 → 下游天猫正式上架（模拟网关 _downstream_config）。

不经 taskhub：本机顺序执行 prepare_product(tmall) 再 tmall_publish(formal)。
网关路径请用管理页「天猫上架 + 飞书上架数据准备」，或投递
``apps/jobs/tmall_prepare_then_publish.example.json`` 到调度。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

RECORD_ID = "reczz28hfCwYuSDp"
CAT_ID = "121414004"
OUT = ROOT / "logs" / "tmall_prepare_then_publish_result.json"


def main() -> int:
    load_envs("tmall", "doudian")
    from apps.feishu.prepare_product import run as prepare_run
    from apps.tmall_publish import AutoPublishError, run as publish_run

    print("步骤:上游 feishu_prepare_product platform=tmall", flush=True)
    prepared = prepare_run(
        {
            "platform": "tmall",
            "source": {"record_id": RECORD_ID},
            "record_id": RECORD_ID,
        }
    )
    if not prepared.get("ok"):
        print("PREPARE_FAIL", prepared.get("error"))
        OUT.write_text(
            json.dumps({"ok": False, "stage": "prepare", "error": prepared}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return 1

    task_param = prepared.get("task_param") or {}
    specs = task_param.get("规格模板_list")
    print(
        "步骤:准备完成 specs=",
        type(specs).__name__,
        "n=",
        len(specs) if isinstance(specs, (dict, list)) else 0,
        "attrs=",
        len(task_param.get("上架属性") or {}),
        flush=True,
    )

    payload = {
        "record_id": RECORD_ID,
        "task_param": task_param,
        "cat_id": CAT_ID,
        "submit_mode": "formal",
        "use_probe_defaults": False,
        "update_feishu": True,
        "ensure_login": False,
        "export_session": False,
        "preview_draft": True,
        "result_path": str(OUT),
        "media_dir": str(ROOT / "logs" / "tmall_publish_media"),
        "prepared_upstream_task_id": "local-probe",
    }
    session = ROOT / "tmall" / ".tmall_session.json"
    if not session.is_file():
        print("WARN 无 Session，正式上架可能失败；请先登录导出 Cookie", flush=True)

    print("步骤:下游 tmall_publish submit_mode=formal", flush=True)
    try:
        result = publish_run(payload)
    except AutoPublishError as exc:
        print("PUBLISH_FAIL", exc)
        OUT.write_text(
            json.dumps(
                {
                    "ok": False,
                    "stage": "publish",
                    "error": str(exc),
                    "prepare_ok": True,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return 1

    summary = {
        "ok": result.get("ok"),
        "status": result.get("status"),
        "submit_mode": result.get("submit_mode"),
        "itemId": (result.get("draft") or {}).get("itemId"),
        "feishu": result.get("feishu"),
        "sku0": (result.get("mapped") or {}).get("sku0"),
    }
    print("OK", json.dumps(summary, ensure_ascii=False)[:1200])
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
