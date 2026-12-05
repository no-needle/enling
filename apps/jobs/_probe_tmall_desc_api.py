# -*- coding: utf-8 -*-
"""纯接口：详情（旺铺/xiangqing）最小写入，再打 CHECK。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

CAT_ID = "121414004"
OUT = ROOT / "logs" / "tmall_desc_api.json"
TITLE = "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"


def main() -> int:
    load_envs("tmall")
    from tmall.client import TmallClient
    from tmall.publish.draft import parse_draft_response
    from tmall.publish.form_build import build_form_values, dump_form_sample
    from tmall.publish.schema import fetch_publish_schema
    from tmall.publish.upload import upload_main_image

    client = TmallClient()
    client.load_session()
    schema = fetch_publish_schema(client, CAT_ID)
    g = schema.get("global") or {}
    item_id = str(g.get("id") or "")
    user_id = None
    fv0 = schema.get("form_values") or {}
    desc0 = fv0.get("descRepublicOfSell") if isinstance(fv0, dict) else {}
    if isinstance(desc0, dict):
        user_id = (desc0.get("descPageCommitParam") or {}).get("userId")
    result = {"item_id": item_id, "user_id": user_id, "rows": []}

    def row(name, resp):
        text = resp.text or ""
        try:
            body = resp.json()
        except Exception:
            body = None
        entry = {
            "name": name,
            "http": resp.status_code,
            "url": str(resp.url)[:200],
            "is_html": text.lstrip().startswith("<"),
            "top": sorted(body.keys())[:30] if isinstance(body, dict) else [],
            "preview": text[:500],
            "body": body if isinstance(body, dict) else None,
        }
        result["rows"].append(entry)
        print(name, entry["http"], entry["top"], entry["preview"][:160].replace("\n", " "), flush=True)
        return entry

    # 1) GetToken
    tok = client.get(
        "https://xiangqing.wangpu.taobao.com/GetToken.do",
        headers={
            "Referer": "https://sell.xiangqing.taobao.com/",
            "Accept": "application/json, text/plain, */*",
        },
    )
    row("GetToken", tok)

    # 2) 试常见 commit 接口：用主图 HTML 最小详情
    media = ROOT / "logs" / "tmall_publish_media"
    imgs = list(media.glob("*.jpg")) + list(media.glob("*.png"))
    image = upload_main_image(
        client, imgs[0], referer=schema.get("publish_url") or ""
    )
    img_url = image.get("url")
    html = f'<p><img src="{img_url}" /></p>'

    # 多种可能的 commit body
    candidates = [
        (
            "commit_item_description",
            "https://xiangqing.wangpu.taobao.com/template/ajax/commit_item_description.do",
            {
                "itemId": item_id,
                "catId": CAT_ID,
                "description": html,
                "desc": html,
                "content": html,
            },
        ),
        (
            "commit_json",
            "https://xiangqing.wangpu.taobao.com/template/ajax/commit_item_description.do",
            None,  # json body below
        ),
    ]

    for name, url, form in candidates:
        if form is not None:
            resp = client.post(
                url,
                data=form,
                headers={
                    "Referer": f"https://sell.xiangqing.taobao.com/new_user_panel.htm?itemId={item_id}",
                    "Origin": "https://sell.xiangqing.taobao.com",
                    "x-requested-with": "XMLHttpRequest",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "Accept": "application/json, text/javascript, */*; q=0.01",
                },
            )
            row(name, resp)
        else:
            resp = client.post(
                url,
                json_body={
                    "itemId": int(item_id) if item_id.isdigit() else item_id,
                    "catId": int(CAT_ID),
                    "description": html,
                },
                headers={
                    "Referer": f"https://sell.xiangqing.taobao.com/new_user_panel.htm?itemId={item_id}",
                    "Origin": "https://sell.xiangqing.taobao.com",
                    "Accept": "application/json, text/plain, */*",
                },
            )
            row(name, resp)

    # 3) 组 formValues 后 CHECK；详情字段尽量塞 html
    mapped = {
        "title": TITLE,
        "shopping_title": TITLE,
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
    # 尝试在 desc 结构上挂 content
    desc = fv.get("descRepublicOfSell")
    if isinstance(desc, dict):
        desc = json.loads(json.dumps(desc))
        commit = desc.setdefault("descPageCommitParam", {})
        commit["changed"] = True
        # 常见挂载点试探
        for key in ("content", "html", "desc", "description", "value"):
            desc[key] = html
            commit[key] = html
        fv["descRepublicOfSell"] = desc
    # modularDesc：塞一个自定义图片模块（结构未知，先用简单 dict）
    fv["modularDesc"] = [
        {
            "id": 127,
            "name": "商品展示",
            "required": False,
            "custom": False,
            "data": {"images": [{"url": img_url}]},
            "images": [{"url": img_url}],
            "content": html,
        }
    ]
    print("sample", dump_form_sample(fv), flush=True)

    check = client.post(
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
        cbody = check.json()
    except Exception:
        cbody = check.text[:400]
    parsed = parse_draft_response(cbody, http_status=check.status_code)
    result["check"] = {
        "ok": parsed.get("ok"),
        "formError": parsed.get("formError"),
        "gm": parsed.get("globalMessage"),
    }
    print("CHECK", result["check"], flush=True)

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
