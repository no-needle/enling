# -*- coding: utf-8 -*-
"""纯接口：专攻 asyncOpt CHECK / shoppingTitleCheck 的 title 形态。

submit.htm 会被 x5sec 挤爆；CHECK 能返回业务 JSON，用来锁定标题字段包装。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

CAT_ID = "121414004"
OUT = ROOT / "logs" / "tmall_title_check_api.json"
TITLE = "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"


def main() -> int:
    load_envs("tmall")
    from tmall.client import TmallClient
    from tmall.publish.schema import fetch_publish_schema

    client = TmallClient()
    client.load_session()
    schema = fetch_publish_schema(client, CAT_ID)
    g = schema.get("global") or {}
    item_id = str(g.get("id") or "")
    publish_url = schema.get("publish_url") or ""
    referer = publish_url or f"https://{client.domain}/tmall/publish.htm?catId={CAT_ID}"

    variants = [
        ("only_str", TITLE),
        ("wrap_title_str", {"title": TITLE}),
        ("wrap_title_obj", {"title": {"title": TITLE}}),
        ("wrap_value", {"title": {"value": TITLE}}),
        ("wrap_text", {"title": {"text": TITLE}}),
        ("wrap_custom", {"title": {"customValue": TITLE}}),
        ("shopping_only", {"shopping_title": {"title": TITLE}}),
        ("both_str", {"title": TITLE, "shopping_title": {"title": TITLE}}),
        (
            "both_obj",
            {
                "title": {"title": TITLE},
                "shopping_title": {"title": TITLE},
            },
        ),
        ("title_list", {"title": {"title": [TITLE]}}),
        ("empty_title_obj", {"title": {}}),
        ("title_null", {"title": None}),
    ]

    rows = []

    def check(name: str, json_body, *, opt: str = "CHECK", extra: dict | None = None):
        form = {
            "catId": CAT_ID,
            "jsonBody": json.dumps(json_body, ensure_ascii=False),
        }
        if item_id:
            form["itemId"] = item_id
        form["globalExtendInfo"] = json.dumps(
            {
                "startTraceId": g.get("gpfRenderTrace")
                or f"py-{int(time.time() * 1000)}",
                "skuDecoupling": "true",
                "fromAIPublish": "true",
                "id": item_id,
                "noIcmp": "true",
            },
            ensure_ascii=False,
        )
        if extra:
            form.update(extra)
        resp = client.post(
            f"/tmall/asyncOpt.htm?optType={opt}",
            data=form,
            headers={
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "x-requested-with": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Referer": referer,
                "Origin": f"https://{client.domain}",
                "bx-v": "2.5.37",
            },
        )
        text = resp.text or ""
        try:
            body = resp.json()
        except Exception:
            body = None
        models = (body or {}).get("models") if isinstance(body, dict) else None
        row = {
            "name": name,
            "opt": opt,
            "http": resp.status_code,
            "is_html": text.lstrip().startswith("<"),
            "gm": (models or {}).get("globalMessage") if models else None,
            "fe": (models or {}).get("formError") if models else None,
            "top": sorted(body.keys())[:20] if isinstance(body, dict) else [],
            "preview": text[:300],
            "sent": json_body if not isinstance(json_body, dict) or len(str(json_body)) < 200 else {k: json_body.get(k) for k in list(json_body)[:6]},
        }
        rows.append(row)
        print(
            name,
            opt,
            "gm=",
            row["gm"],
            "fe=",
            json.dumps(row["fe"], ensure_ascii=False)[:120] if row["fe"] else None,
            flush=True,
        )

    for name, body in variants:
        check(name, body)

    # shoppingTitleCheck / titleFullRecommend 对照
    check(
        "shoppingTitleCheck_both",
        {"title": TITLE, "shopping_title": {"title": TITLE}},
        opt="shoppingTitleCheck",
    )
    check(
        "shoppingTitlediagnoseCheck",
        {"title": TITLE, "shopping_title": {"title": TITLE}},
        opt="shoppingTitlediagnoseCheck",
    )

    # 把 schema 默认 formValues 拷出来只改 title
    fv = dict(schema.get("form_values") or {})
    fv["title"] = TITLE
    fv["shopping_title"] = {"title": TITLE}
    check("full_fv_str_title", fv)

    fv2 = dict(schema.get("form_values") or {})
    fv2["title"] = {"title": TITLE}
    fv2["shopping_title"] = {"title": TITLE}
    check("full_fv_obj_title", fv2)

    out = {
        "item_id": item_id,
        "rows": rows,
        "pass_candidates": [
            r["name"]
            for r in rows
            if isinstance(r.get("gm"), dict) and r["gm"].get("type") == "success"
            or (
                isinstance(r.get("fe"), dict)
                and "title" not in r["fe"]
                and r.get("gm") is not None
            )
        ],
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, "pass_candidates", out["pass_candidates"], flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
