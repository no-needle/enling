# -*- coding: utf-8 -*-
"""临时：从旧网关查天猫任务详情，看是否带飞书字段。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from common.taskhub.client import TaskHubClient  # noqa: E402


def main() -> int:
    base = os.getenv("TASKHUB_LEGACY_BASE_URL", "").strip()
    token = os.getenv("TASKHUB_LEGACY_TOKEN", "").strip()
    if not base or not token:
        print("missing legacy config")
        return 1
    client = TaskHubClient(base_url=base, token=token)
    items = client.list_statuses("天猫", "哇爱旗舰店", status=None, limit=50)
    target = None
    for item in items:
        if item.get("record_id") == "reczz28gc9RqLmYa" or item.get("task_id") == "1796200223905-0":
            target = item
            break
        if item.get("link_no") == "LBLJ2026120219585":
            target = item
            break
    print("matched", bool(target), "total", len(items))
    if not target:
        # print first few keys
        if items:
            print("sample_keys", sorted(items[0].keys()))
            print("sample_ids", [(i.get("task_id"), i.get("record_id"), i.get("link_no")) for i in items[:5]])
        return 1
    # 脱敏：只打结构
    keys = sorted(target.keys())
    print("keys", keys)
    for k in ("task_id", "record_id", "link_no", "channel", "shop", "status"):
        print(k, target.get(k))
    for nest in ("task_param", "task_params", "payload", "fields", "extra"):
        v = target.get(nest)
        if isinstance(v, dict):
            print(nest, "dict_keys", sorted(v.keys())[:30], "n", len(v))
        elif v is not None:
            print(nest, type(v).__name__, str(v)[:120])
    out = ROOT / "logs" / "tmall_legacy_task.json"
    out.write_text(json.dumps(target, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
