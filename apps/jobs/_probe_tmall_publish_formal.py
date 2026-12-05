# -*- coding: utf-8 -*-
"""联调：reczz28hfCwYuSDp → 正式上架 + 飞书回写。

走关联规格表真实价库（use_probe_defaults=false）；有 Session 时关登录。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

RECORD_ID = "reczz28hfCwYuSDp"
OUT = ROOT / "logs" / "tmall_publish_formal_result.json"


def main() -> int:
    load_envs("tmall")
    from apps.tmall_publish import AutoPublishError, run

    payload: dict = {
        "record_id": RECORD_ID,
        "cat_id": "121414004",
        "submit_mode": "formal",
        "use_probe_defaults": False,
        "update_feishu": True,
        "ensure_login": True,
        "export_session": True,
        "preview_draft": True,
        "result_path": str(OUT),
        "media_dir": str(ROOT / "logs" / "tmall_publish_media"),
    }
    session = ROOT / "tmall" / ".tmall_session.json"
    if session.is_file() and not payload.get("shop_info"):
        payload["ensure_login"] = False
        payload["export_session"] = False
        print("session_present ensure_login=false", flush=True)

    try:
        result = run(payload)
    except AutoPublishError as exc:
        print("FAIL", exc)
        OUT.write_text(
            json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return 1
    summary = {
        k: result.get(k)
        for k in ("ok", "status", "submit_mode", "draft", "feishu", "mapped", "category")
    }
    print("OK", json.dumps(summary, ensure_ascii=False)[:1600])
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
