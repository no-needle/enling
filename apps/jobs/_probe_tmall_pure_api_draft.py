# -*- coding: utf-8 -*-
"""纯接口探索：不打开 Playwright，只靠 Session 打草稿链路。

目标：找出能过百侠 + 过 CHK_BASIC_REQUIRED 的请求形态。
结果：logs/tmall_pure_api_draft.json
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

CAT_ID = "121414004"
OUT = ROOT / "logs" / "tmall_pure_api_draft.json"
TITLE = "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"


def _parse(resp):
    text = resp.text or ""
    try:
        body = resp.json()
    except Exception:
        body = None
    models = (body or {}).get("models") if isinstance(body, dict) else None
    return {
        "http": resp.status_code,
        "final_url": str(resp.url)[:200],
        "is_html": text.lstrip().startswith("<"),
        "ct": resp.headers.get("content-type", ""),
        "gm": (models or {}).get("globalMessage") if models else None,
        "fe": (models or {}).get("formError") if models else None,
        "top_keys": sorted(body.keys())[:30] if isinstance(body, dict) else [],
        "preview": text[:400],
        "set_cookie_n": len(resp.headers.get("Set-Cookie") or ""),
    }


def main() -> int:
    load_envs("tmall")
    from tmall.client import TmallClient
    from tmall.publish.form_build import build_form_values
    from tmall.publish.schema import fetch_publish_schema
    from tmall.publish.upload import upload_main_image

    client = TmallClient()
    client.load_session()

    # 素材：优先已下载主图
    media = ROOT / "logs" / "tmall_publish_media"
    imgs = sorted(media.glob("*.jpg")) + sorted(media.glob("*.png"))
    if not imgs:
        # 最小可用 jpeg（非 1x1）
        import struct
        import zlib

        def _png(w, h, rgb=(200, 180, 160)):
            def chunk(tag, data):
                return (
                    struct.pack(">I", len(data))
                    + tag
                    + data
                    + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
                )

            raw = b"".join(
                b"\x00" + bytes(rgb) * w for _ in range(h)
            )
            return (
                b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 9))
                + chunk(b"IEND", b"")
            )

        media.mkdir(parents=True, exist_ok=True)
        p = media / "probe220.png"
        p.write_bytes(_png(220, 220))
        imgs = [p]

    result: dict = {"cat_id": CAT_ID, "media": str(imgs[0]), "rows": []}

    schema = fetch_publish_schema(client, CAT_ID)
    publish_url = schema.get("publish_url") or ""
    g = schema.get("global") or {}
    item_id = str(g.get("id") or g.get("itemId") or "")
    result["item_id"] = item_id
    result["publish_url"] = publish_url[:240]
    result["global_keys"] = sorted(g.keys())

    # 再 GET 一次发布页，吃可能的 Set-Cookie / 同步 referer
    warm = client.get(
        publish_url or f"/tmall/publish.htm?catId={CAT_ID}",
        headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": f"https://{client.domain}/tmall/ai/category.htm",
        },
    )
    result["warm"] = {
        "http": warm.status_code,
        "final": str(warm.url)[:200],
        "len": len(warm.text or ""),
    }

    image = upload_main_image(client, imgs[0], referer=publish_url)
    result["upload"] = {
        "source": image.get("source"),
        "url": image.get("url"),
        "pix": image.get("pix"),
    }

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
    base_fv = build_form_values(schema, mapped, image=image)

    def post_submit(name: str, form: dict, *, path: str, extra_headers: dict | None = None):
        headers = {
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Referer": publish_url or f"https://{client.domain}/tmall/publish.htm?catId={CAT_ID}",
            "Origin": f"https://{client.domain}",
            "bx-v": "2.5.37",
        }
        if extra_headers:
            headers.update(extra_headers)
        resp = client.post(path, data=form, headers=headers)
        row = {"name": name, "path": path, "form_keys": sorted(form.keys()), **_parse(resp)}
        result["rows"].append(row)
        print(
            name,
            "html=",
            row["is_html"],
            "gm=",
            row["gm"],
            "fe=",
            json.dumps(row["fe"], ensure_ascii=False)[:160] if row["fe"] else None,
            flush=True,
        )
        return row

    def make_form(fv: dict, *, with_global: bool = False, with_all_optional: bool = False) -> dict:
        form = {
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
        }
        if g.get("tmSpuPublishType") not in (None, ""):
            form["tmSpuPublishType"] = str(g.get("tmSpuPublishType"))
        if with_all_optional:
            for key, src in (
                ("k", g.get("k")),
                ("submitUrlDataKey", g.get("scUrlDataComp")),
                ("roleType", g.get("roleType")),
                ("dbDraftId", g.get("dbDraftId")),
            ):
                if src not in (None, ""):
                    form[key] = (
                        json.dumps(src, ensure_ascii=False)
                        if isinstance(src, (dict, list))
                        else str(src)
                    )
            if g.get("scmExtendInfo") not in (None, ""):
                sce = g.get("scmExtendInfo")
                form["globalScmExtendInfo"] = (
                    json.dumps(sce, ensure_ascii=False)
                    if isinstance(sce, (dict, list))
                    else str(sce)
                )
        if with_global:
            models = schema.get("models") or {}
            glob = models.get("global")
            if isinstance(glob, dict):
                form["global"] = json.dumps(glob, ensure_ascii=False)
        return form

    title_variants = {
        "str": TITLE,
        "obj_title": {"title": TITLE},
        "obj_value": {"value": TITLE},
        "obj_text": {"text": TITLE},
        "empty_obj_then_shopping": {},  # title={} shopping 带字
    }

    # 1) 先打 asyncOpt CHECK（若存在）
    check_form = {
        "catId": CAT_ID,
        "itemId": item_id,
        "jsonBody": json.dumps(base_fv, ensure_ascii=False),
        "globalExtendInfo": json.dumps(
            {
                "startTraceId": f"py-{int(time.time() * 1000)}",
                "skuDecoupling": "true",
                "fromAIPublish": "true",
                "id": item_id,
                "noIcmp": "true",
            },
            ensure_ascii=False,
        ),
    }
    post_submit(
        "asyncOpt_CHECK",
        check_form,
        path="/tmall/asyncOpt.htm?optType=CHECK",
    )

    # 2) previewDraft
    post_submit(
        "preview_min",
        make_form(base_fv, with_global=True),
        path="/tmall/partEdit/previewDraftSubmit.htm?partEditScene=previewDraft",
    )

    # 3) 标题形态 × submit draft
    for name, title_val in title_variants.items():
        fv = json.loads(json.dumps(base_fv))  # deep copy via json
        if name == "empty_obj_then_shopping":
            fv["title"] = {}
            fv["shopping_title"] = {"title": TITLE}
        else:
            fv["title"] = title_val
            fv["shopping_title"] = {
                "title": TITLE if isinstance(title_val, str) else TITLE
            }
        post_submit(
            f"draft_title_{name}",
            make_form(fv, with_all_optional=True),
            path="/tmall/submit.htm?submitType=draft",
        )

    # 4) 最小字段集（对齐实抓：catId/itemId/jsonBody/globalExtendInfo/tmSpuPublishType）
    fv = json.loads(json.dumps(base_fv))
    fv["title"] = TITLE
    post_submit(
        "draft_min_keys",
        make_form(fv, with_all_optional=False),
        path="/tmall/submit.htm?submitType=draft",
    )

    # 5) draftSubmit.htm 旁路
    post_submit(
        "draftSubmit_htm",
        make_form(fv, with_global=True, with_all_optional=True),
        path="/tmall/draftSubmit.htm",
    )

    # 6) 换 Accept / 去掉 bx-v / 加 sec-ch-ua
    post_submit(
        "draft_browserish_headers",
        make_form(fv, with_all_optional=True),
        path="/tmall/submit.htm?submitType=draft",
        extra_headers={
            "Accept": "*/*",
            "sec-ch-ua": '"Chromium";v="131", "Not_A Brand";v="24"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
        },
    )

    # 汇总
    result["summary"] = [
        {
            "name": r["name"],
            "is_html": r["is_html"],
            "gm": r["gm"],
            "fe_keys": list((r["fe"] or {}).keys()) if isinstance(r.get("fe"), dict) else None,
        }
        for r in result["rows"]
    ]
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, "rows", len(result["rows"]), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
