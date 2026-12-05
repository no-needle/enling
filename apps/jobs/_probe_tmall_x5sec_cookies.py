# -*- coding: utf-8 -*-
"""纯接口辅助：从自动化 Chrome **只读 Cookie**（不点表单）合并进 Session 后再提交草稿。

上架请求本身仍是 HTTP；浏览器仅用于把可能存在的 x5sec / 百侠 Cookie 同步过来。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

CAT_ID = "121414004"
OUT = ROOT / "logs" / "tmall_x5sec_draft.json"
TITLE = "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"


def merge_browser_cookies(client, page) -> list[str]:
    """把 page context cookies 写进 requests Session；返回新出现的敏感名（脱敏）。"""
    raw = page.context.cookies()
    added = []
    for c in raw:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "")
        value = str(c.get("value") or "")
        if not name or not value:
            continue
        domain = c.get("domain") or None
        path = c.get("path") or "/"
        client.session.cookies.set(name, value, domain=domain, path=path)
        low = name.lower()
        if any(x in low for x in ("x5", "bx", "umid", "tfstk", "isg", "cookie2")):
            added.append(name)
    return sorted(set(added))


def main() -> int:
    load_envs("tmall")
    from tmall.browser.runtime import launch_tmall_page
    from tmall.client import TmallClient
    from tmall.publish.draft import publish_to_warehouse_draft, parse_draft_response
    from tmall.publish.form_build import build_form_values, dump_form_sample
    from tmall.publish.schema import fetch_publish_schema
    from tmall.publish.upload import upload_main_image

    client = TmallClient()
    client.load_session()

    # 先用纯 Session 拉 schema / 传图 / 组表
    schema = fetch_publish_schema(client, CAT_ID)
    media = ROOT / "logs" / "tmall_publish_media"
    imgs = list(media.glob("*.jpg")) + list(media.glob("*.png"))
    image = upload_main_image(client, imgs[0], referer=schema.get("publish_url") or "")
    mapped = {
        "title": TITLE,
        "shopping_title": "哇爱刀纸产妇专用",  # ≤15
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

    # CHECK（纯 Session）
    import time

    g = schema.get("global") or {}
    item_id = str(g.get("id") or "")
    creap = client.post(
        "/tmall/asyncOpt.htm?optType=CHECK",
        data={
            "catId": CAT_ID,
            "itemId": item_id,
            "jsonBody": json.dumps(fv, ensure_ascii=False),
            "globalExtendInfo": json.dumps(
                {
                    "startTraceId": g.get("gpfRenderTrace")
                    or f"py-{int(time.time() * 1000)}",
                    "skuDecoupling": "true",
                    "fromAIPublish": "true",
                    "id": item_id,
                    "noIcmp": "true",
                },
                ensure_ascii=False,
            ),
        },
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "Referer": schema.get("publish_url") or "",
            "Origin": f"https://{client.domain}",
            "bx-v": "2.5.37",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        },
    )
    try:
        cbody = creap.json()
    except Exception:
        cbody = creap.text[:400]
    check = parse_draft_response(cbody, http_status=creap.status_code)
    print("CHECK", check.get("ok"), check.get("formError"), flush=True)

    cookie_names = []
    with launch_tmall_page() as page:
        # 只导航发布页吃 Cookie，不点任何按钮/输入框
        url = schema.get("publish_url")
        page.goto(url, wait_until="load", timeout=60_000)
        page.wait_for_timeout(2500)
        cookie_names = merge_browser_cookies(client, page)
        print("merged_cookies", cookie_names, flush=True)
        # 落盘更新 session，后续纯 HTTP 可复用
        path = client.save_session()
        print("session_saved", path, flush=True)

    schema_for_submit = {k: v for k, v in schema.items() if k != "window_json"}
    draft = publish_to_warehouse_draft(
        client, schema_for_submit, fv, do_preview=False
    )
    print(
        "DRAFT",
        draft.get("ok"),
        draft.get("channel"),
        draft.get("formError"),
        (draft.get("submit") or {}).get("error")
        or (draft.get("submit") or {}).get("error_preview", "")[:220],
        flush=True,
    )

    out = {
        "check": {
            "ok": check.get("ok"),
            "formError": check.get("formError"),
            "gm": check.get("globalMessage"),
        },
        "merged_cookie_names": cookie_names,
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
                    "error",
                    "ret",
                    "punish_url",
                    "globalMessage",
                    "formError",
                    "channel",
                    "http_status",
                    "error_preview",
                )
            },
        },
        "form_sample": dump_form_sample(fv),
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, flush=True)
    return 0 if draft.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
