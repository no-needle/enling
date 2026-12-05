# -*- coding: utf-8 -*-
"""纯接口：get_template + 猜测的详情保存路径。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402


def main() -> int:
    load_envs("tmall")
    from tmall.client import TmallClient
    from tmall.publish.schema import fetch_publish_schema
    from tmall.publish.upload import upload_main_image

    c = TmallClient()
    c.load_session()
    s = fetch_publish_schema(c, "121414004")
    g = s.get("global") or {}
    item_id = str(g.get("id") or "")
    fv0 = s.get("form_values") or {}
    desc = fv0.get("descRepublicOfSell") or {}
    commit = desc.get("descPageCommitParam") or {}
    render = desc.get("descPageRenderParam") or {}
    user_id = commit.get("userId") or render.get("userId")
    print("item", item_id, "user", user_id, flush=True)

    q = (
        "https://sell.xiangqing.taobao.com/template/ajax/get_template.do"
        f"?isAdescription=1&catId=121414004&itemId={item_id}&clientType=1&isV3=true"
        f"&syncSaveDesc=true&userId={user_id}&templateId=0&bizSource=sell"
        "&descDomain=%2F%2Fg.alicdn.com&descVersion=2.0.9&newItem=true"
        "&bseller=true&smart=false&editType=high"
    )
    r = c.get(
        q,
        headers={
            "Referer": "https://sell.publish.tmall.com/",
            "Accept": "application/json, text/plain, */*",
        },
    )
    print("get_template", r.status_code, (r.text or "")[:400], flush=True)
    try:
        tb = r.json()
        (ROOT / "logs" / "tmall_get_template.json").write_text(
            json.dumps(tb, ensure_ascii=False, indent=2)[:8000],
            encoding="utf-8",
        )
        print("get_template_keys", list(tb.keys())[:30] if isinstance(tb, dict) else None)
    except Exception as exc:
        print("parse", exc)

    imgs = list((ROOT / "logs" / "tmall_publish_media").glob("*.jpg"))
    image = upload_main_image(c, imgs[0], referer=s.get("publish_url") or "")
    html = f'<p><img src="{image["url"]}" style="max-width:100%"/></p>'

    for path in [
        "https://sell.xiangqing.taobao.com/template/ajax/save_template.do",
        "https://sell.xiangqing.taobao.com/template/ajax/save_desc.do",
        "https://sell.xiangqing.taobao.com/template/ajax/commit.do",
        "https://sell.xiangqing.taobao.com/template/ajax/commit_item_description.do",
        "https://xiangqing.wangpu.taobao.com/template/ajax/commit_item_description.do",
    ]:
        resp = c.post(
            path,
            data={
                "itemId": item_id,
                "catId": "121414004",
                "userId": str(user_id or ""),
                "clientType": "1",
                "bizSource": "sell",
                "description": html,
                "content": html,
                "desc": html,
                "syncSaveDesc": "true",
                "isV3": "true",
                "newItem": "true",
            },
            headers={
                "Referer": (
                    "https://sell.xiangqing.taobao.com/new_user_panel.htm"
                    f"?itemId={item_id}"
                ),
                "Origin": "https://sell.xiangqing.taobao.com",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "x-requested-with": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
            },
        )
        print(
            path.rsplit("/", 1)[-1],
            resp.status_code,
            (resp.text or "")[:180].replace("\n", " "),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
