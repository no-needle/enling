# -*- coding: utf-8 -*-
"""临时：按链接编号找飞书记录并跑天猫 prepare / 打印字段摘要。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
load_dotenv(ROOT / ".env")

from doudian.publish.feishu.load import build_bitable_client  # noqa: E402
from apps.feishu import prepare_product  # noqa: E402

LINK = "LBLJ2026120219585"
RECORD = "reczz28gc9RqLmYa"


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, dict) and "text" in item:
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "".join(parts)
    return str(value or "")


def main() -> int:
    d = dotenv_values(ROOT / "doudian" / ".env")
    token = (d.get("DOUDIAN_FEISHU_APP_TOKEN") or "").strip()
    table = (d.get("DOUDIAN_FEISHU_PRODUCT_TABLE") or "").strip()
    client = build_bitable_client()

    found_id = None
    filt = f'CurrentValue.[链接编号]="{LINK}"'
    try:
        items = client.list_records(token, table, page_size=50, filter=filt, max_pages=5)
        print("filter_count", len(items))
        for it in items:
            rid = it.get("record_id") or it.get("id")
            fields = it.get("fields") or {}
            print("hit", rid, "channel", _text(fields.get("销售渠道")))
            found_id = rid
            break
    except Exception as exc:  # noqa: BLE001
        print("filter_error", type(exc).__name__, exc)

    if not found_id:
        # 全表扫（限页）按链接编号
        try:
            items = client.list_records(token, table, page_size=100, max_pages=20)
            for it in items:
                fields = it.get("fields") or {}
                if LINK in _text(fields.get("链接编号")):
                    found_id = it.get("record_id") or it.get("id")
                    print("scan_hit", found_id)
                    break
            else:
                print("scan_done", len(items), "no_link")
        except Exception as exc:  # noqa: BLE001
            print("scan_error", type(exc).__name__, exc)

    # 交替 base（天猫属性模版里出现过）
    for alt in ("Jc3jbv27saH8nwsTwtwca8hwnze",):
        try:
            data = client.get_record(alt, table, RECORD)
            fields = (data.get("record") or {}).get("fields")
            print("alt_base", alt, "ok", isinstance(fields, dict), "n", len(fields or {}))
            if fields:
                found_id = RECORD
        except Exception as exc:  # noqa: BLE001
            print("alt_base", alt, type(exc).__name__, exc)

    rid = found_id or RECORD
    out = prepare_product.run(
        {
            "platform": "天猫",
            "source": {"record_id": rid, "link_no": LINK, "channel": "天猫"},
            "record_id": rid,
        }
    )
    print("prepare_ok", out.get("ok"), "error", out.get("error"))
    if out.get("ok"):
        tp = out.get("task_param") or {}
        summary = {
            "record_id": rid,
            "field_count": len(tp),
            "keys": sorted(tp.keys())[:40],
            "链接编号": _text(tp.get("链接编号")),
            "销售渠道": _text(tp.get("销售渠道")),
            "销售产品": _text(tp.get("销售产品")),
            "完整类目": _text(tp.get("完整类目")),
        }
        out_path = ROOT / "logs" / "tmall_prepare_result.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps({"summary": summary, "task_param": tp}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print("wrote", out_path)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
