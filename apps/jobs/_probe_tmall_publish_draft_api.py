# -*- coding: utf-8 -*-
"""联调：reczz28hfCwYuSDp → 纯接口仓库草稿（不点正式上架）。

优先复用 logs/tmall_prepare_result.json；Session 已存在时可
``ensure_login=false``。结果写 logs/tmall_publish_result.json。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

RECORD_ID = "reczz28hfCwYuSDp"
PREPARE = ROOT / "logs" / "tmall_prepare_result.json"
OUT = ROOT / "logs" / "tmall_publish_result.json"


def main() -> int:
    load_envs("tmall")
    from apps.tmall_publish import AutoPublishError, run

    payload: dict = {
        "record_id": RECORD_ID,
        # 与既有探活页一致；飞书「完整类目」若漂移可靠此钉死叶子。
        "cat_id": "121414004",
        # 本色刀纸联调：允许缺属性/规格时用探针默认；生产任务勿开。
        "use_probe_defaults": True,
        "ensure_login": True,
        "export_session": True,
        "preview_draft": True,
        "result_path": str(OUT),
        "media_dir": str(ROOT / "logs" / "tmall_publish_media"),
    }
    if PREPARE.is_file():
        data = json.loads(PREPARE.read_text(encoding="utf-8"))
        task = data.get("task_param") or data.get("task_params")
        if isinstance(task, dict) and task:
            payload["task_params"] = task
            print("reuse_prepare", PREPARE)

    # 无 shop_info 时若 ensure_login 需要账号会失败；有 Session 可关登录/导出。
    session = ROOT / "tmall" / ".tmall_session.json"
    if session.is_file() and not payload.get("shop_info"):
        payload["ensure_login"] = False
        payload["export_session"] = False
        print("session_present pure-api ensure_login=false", flush=True)

    try:
        result = run(payload)
    except AutoPublishError as exc:
        print("FAIL", exc)
        OUT.write_text(
            json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return 1
    print("OK", json.dumps({k: result.get(k) for k in ("ok", "status", "draft", "upload", "category")}, ensure_ascii=False)[:1200])
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
