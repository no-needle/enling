# -*- coding: utf-8 -*-
"""纯接口：title={title:[...]} 形态下打 CHECK + submit.htm?submitType=draft。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

CAT_ID = "121414004"
OUT = ROOT / "logs" / "tmall_draft_title_fixed.json"
TITLE = "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"


def main() -> int:
    load_envs("tmall")
    from tmall.client import TmallClient
    from tmall.publish.form_build import build_form_values, dump_form_sample
    from tmall.publish.schema import fetch_publish_schema
    from tmall.publish.upload import upload_main_image
    from tmall.publish.draft import (
        build_draft_form,
        parse_draft_response,
        publish_to_warehouse_draft,
    )

    client = TmallClient()
    client.load_session()
    schema = fetch_publish_schema(client, CAT_ID)
    media = ROOT / "logs" / "tmall_publish_media"
    imgs = list(media.glob("*.jpg")) + list(media.glob("*.png"))
    if not imgs:
        raise SystemExit("no media")
    image = upload_main_image(
        client, imgs[0], referer=schema.get("publish_url") or ""
    )
    mapped = {
        "title": TITLE,
        "shopping_title": TITLE[:20],
        "brand": "哇爱",
        "freight_name": "",
        "attrs": {
            "是否有护翼": {"value": 21959, "text": "否"},
            "产品类型": {"value": 6174474, "text": "产妇卫生巾"},
            "适用场景": [{"value": 19544012, "text": "产后护理"}],
        },
        "skus": [{"price": 99, "quantity": 1, "outer_id": ""}],
    }
    fv = build_form_values(schema, mapped, image=image)
    print("sample", dump_form_sample(fv), flush=True)

    # CHECK
    g = schema.get("global") or {}
    item_id = str(g.get("id") or "")
    referer = schema.get("publish_url") or ""
    check_form = {
        "catId": CAT_ID,
        "itemId": item_id,
        "jsonBody": json.dumps(fv, ensure_ascii=False),
        "globalExtendInfo": json.dumps(
            {
                "startTraceId": g.get("gpfRenderTrace") or f"py-{int(time.time()*1000)}",
                "skuDecoupling": "true",
                "fromAIPublish": "true",
                "id": item_id,
                "noIcmp": "true",
            },
            ensure_ascii=False,
        ),
    }
    creap = client.post(
        "/tmall/asyncOpt.htm?optType=CHECK",
        data=check_form,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "Referer": referer,
            "Origin": f"https://{client.domain}",
            "bx-v": "2.5.37",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        },
    )
    try:
        cbody = creap.json()
    except Exception:
        cbody = creap.text[:400]
    check_parsed = parse_draft_response(
        cbody if isinstance(cbody, dict) else cbody, http_status=creap.status_code
    )
    print("CHECK", check_parsed.get("ok"), check_parsed.get("formError"), flush=True)

    schema_for_submit = {k: v for k, v in schema.items() if k != "window_json"}
    draft = publish_to_warehouse_draft(
        client, schema_for_submit, fv, do_preview=True
    )
    print(
        "DRAFT",
        draft.get("ok"),
        draft.get("channel"),
        draft.get("formError"),
        (draft.get("submit") or {}).get("error_preview", "")[:200],
        flush=True,
    )

    out = {
        "check": check_parsed,
        "draft": {
            "ok": draft.get("ok"),
            "status": draft.get("status"),
            "channel": draft.get("channel"),
            "formError": draft.get("formError"),
            "itemId": draft.get("itemId"),
            "submit": {
                k: (draft.get("submit") or {}).get(k)
                for k in (
                    "ok",
                    "globalMessage",
                    "formError",
                    "channel",
                    "http_status",
                    "error_preview",
                    "body_keys",
                    "looks_like_baxia",
                )
            },
            "preview": draft.get("preview"),
        },
        "form_sample": dump_form_sample(fv),
        "form_keys_min": sorted(
            build_draft_form(
                schema_for_submit, fv, include_global=False, include_optional=False
            ).keys()
        ),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, flush=True)
    return 0 if draft.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
