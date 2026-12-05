# -*- coding: utf-8 -*-
"""临时：按浏览器抓到的 form 编码，POST 关键 schema 相关 optType。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tmall.client import TmallClient  # noqa: E402

CAT_ID = "121414004"
# 浏览器页里出现过的草稿/宝贝 id（来自上一次抓包，仅探活）
ITEM_ID = "1106806916134"
TRACE = "213e01cd17964482792604291e0d6a"
REFERER = (
    f"https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_post_opttypes.json"

OPTS = [
    ("/tmall/asyncOpt.htm", "keyProp"),
    ("/tmall/asyncOpt.htm", "itemProp"),
    ("/tmall/asyncOpt.htm", "bindProp"),
    ("/tmall/asyncOpt.htm", "selectProp"),
    ("/tmall/asyncOpt.htm", "aiPublishImageAsyncOpt"),
    ("/tmall/asyncOpt.htm", "yinheWhiteBgImageGenerateAsyncOpt"),
    ("/tmall/asyncOpt.htm", "yinheWhiteBgImageAsyncCheckOpt"),
    ("/tmall/asyncOpt.htm", "refreshDeliveryTemplates"),
    ("/tmall/asyncOpt.htm", "queryTemplateList"),
    ("/tmall/asyncOpt.htm", "skuAiBatchImportAsyncRender"),
    ("/tmall/asyncQuery.htm", "querySaleLimitTemplate"),
]


def global_extend() -> str:
    return json.dumps(
        {
            "startTraceId": TRACE,
            "skuDecoupling": "true",
            "fromAIPublish": "true",
            "id": ITEM_ID,
            "noIcmp": "true",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def main() -> int:
    client = TmallClient()
    client.load_session()
    headers = {
        "x-requested-with": "XMLHttpRequest",
        "referer": REFERER,
        "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
        "accept": "application/json, text/javascript, */*; q=0.01",
        "origin": "https://sell.publish.tmall.com",
    }
    rows = []
    for path, opt in OPTS:
        url = f"https://sell.publish.tmall.com{path}?optType={opt}"
        form = {
            "catId": CAT_ID,
            "itemId": ITEM_ID,
            "jsonBody": "{}",
            "globalExtendInfo": global_extend(),
        }
        resp = client.session.post(url, data=form, headers=headers, timeout=30)
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001
            body = {"_text": (resp.text or "")[:300]}
        summary = {
            "optType": opt,
            "path": path,
            "http_status": resp.status_code,
            "success": body.get("success") if isinstance(body, dict) else None,
            "sessionExpired": body.get("sessionExpired") if isinstance(body, dict) else None,
            "top_keys": sorted(body.keys())[:20] if isinstance(body, dict) else [],
        }
        data = body.get("data") if isinstance(body, dict) else None
        if isinstance(data, dict):
            summary["data_keys"] = sorted(data.keys())[:40]
            summary["data_name"] = data.get("name") or data.get("uiType")
        elif isinstance(data, list):
            summary["data_list_len"] = len(data)
        rows.append(summary)
        print(
            opt,
            summary["http_status"],
            "ok=",
            summary["success"],
            "expired=",
            summary["sessionExpired"],
            "keys=",
            summary.get("data_keys") or summary.get("top_keys"),
        )

    # draftList
    draft_url = (
        "https://sell.publish.tmall.com/sell/draftList.json?"
        + urlencode(
            {
                "catId": CAT_ID,
                "globalExtendInfo": global_extend(),
            }
        )
    )
    draft = client.session.get(
        draft_url,
        headers={
            "x-requested-with": "XMLHttpRequest",
            "referer": REFERER,
            "accept": "application/json, text/javascript, */*; q=0.01",
        },
        timeout=30,
    )
    try:
        draft_body = draft.json()
    except Exception:  # noqa: BLE001
        draft_body = {"_text": (draft.text or "")[:300]}
    rows.append(
        {
            "optType": "draftList",
            "path": "/sell/draftList.json",
            "http_status": draft.status_code,
            "success": draft_body.get("success") if isinstance(draft_body, dict) else None,
            "top_keys": sorted(draft_body.keys())[:20] if isinstance(draft_body, dict) else [],
            "count": draft_body.get("count") if isinstance(draft_body, dict) else None,
        }
    )
    print("draftList", draft.status_code, draft_body.get("success") if isinstance(draft_body, dict) else None)

    OUT.write_text(
        json.dumps({"catId": CAT_ID, "itemId": ITEM_ID, "rows": rows}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
