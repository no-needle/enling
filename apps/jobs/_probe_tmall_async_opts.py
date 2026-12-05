# -*- coding: utf-8 -*-
"""临时：对 publish.htm HTML 暴露的 asyncOpt 做带 Cookie 的 GET 探活。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tmall.client import TmallClient  # noqa: E402

CAT_ID = "121414004"
REFERER = (
    f"https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_asyncopt_probe.json"

# 优先探 schema / 属性 / 运费 / 图片相关
PRIORITY = [
    "keyProp",
    "itemProp",
    "bindProp",
    "aiPublishImageAsyncOpt",
    "refreshDeliveryTemplates",
    "queryTemplateList",
    "queryTemplateByIdNew",
    "queryTemplateContent",
    "querySaleLimitTemplate",
    "salePropValueChangeAsync",
    "multiCascadeChildren",
    "phoneModelChildren",
    "recommendKeyWord",
    "promotionDetail",
    "querySFExpressEnable",
    "propTppAdoption",
    "clickEdit",
    "CHECK",
]


def async_url(opt_type: str, extra: dict | None = None) -> str:
    params = {"optType": opt_type, "catId": CAT_ID}
    if extra:
        params.update(extra)
    return (
        "https://sell.publish.tmall.com/router/asyncOpt.htm?"
        + urlencode(params)
    )


def summarize_body(body) -> dict:
    if not isinstance(body, dict):
        return {"type": type(body).__name__}
    data = body.get("data")
    out = {
        "success": body.get("success"),
        "top_keys": sorted(body.keys())[:30],
        "error": body.get("error") or body.get("message") or body.get("msg"),
    }
    if isinstance(data, dict):
        out["data_name"] = data.get("name") or data.get("uiType")
        out["data_keys"] = sorted(data.keys())[:50]
        # 常见字段抽样
        for key in (
            "label",
            "group",
            "uiType",
            "name",
            "required",
            "info",
            "dataSource",
            "fields",
            "components",
            "props",
            "value",
        ):
            if key in data:
                val = data[key]
                if isinstance(val, list):
                    out[f"{key}_len"] = len(val)
                    if val and isinstance(val[0], dict):
                        out[f"{key}_item0_keys"] = sorted(val[0].keys())[:20]
                elif isinstance(val, dict):
                    out[f"{key}_keys"] = sorted(val.keys())[:20]
                else:
                    out[key] = val if not isinstance(val, str) or len(val) < 120 else val[:120]
    elif isinstance(data, list):
        out["data_list_len"] = len(data)
        if data and isinstance(data[0], dict):
            out["data_item0_keys"] = sorted(data[0].keys())[:20]
    return out


def main() -> int:
    client = TmallClient()
    client.load_session()
    headers = {
        "x-requested-with": "XMLHttpRequest",
        "referer": REFERER,
        "accept": "application/json, text/plain, */*",
    }
    rows = []
    for opt in PRIORITY:
        url = async_url(opt)
        try:
            resp = client.session.get(url, headers=headers, timeout=30)
            try:
                body = resp.json()
            except Exception:  # noqa: BLE001
                body = {"_text": (resp.text or "")[:300]}
            row = {
                "optType": opt,
                "http_status": resp.status_code,
                "url": url,
                "content_type": resp.headers.get("content-type", ""),
                "summary": summarize_body(body),
            }
        except Exception as exc:  # noqa: BLE001
            row = {"optType": opt, "error": str(exc)}
        rows.append(row)
        s = row.get("summary") or {}
        print(
            opt,
            row.get("http_status"),
            "success=",
            s.get("success"),
            "name=",
            s.get("data_name"),
            "keys=",
            (s.get("data_keys") or [])[:8],
            "err=",
            s.get("error"),
        )

    # 图片相关：再试几个常见变体 query
    image_variants = [
        {"optType": "aiPublishImageAsyncOpt", "catId": CAT_ID, "fromSmart": "true"},
        {"optType": "aiPublishImageAsyncOpt", "catId": CAT_ID, "fromAIPublish": "true"},
    ]
    image_rows = []
    for params in image_variants:
        url = "https://sell.publish.tmall.com/router/asyncOpt.htm?" + urlencode(params)
        resp = client.session.get(url, headers=headers, timeout=30)
        try:
            body = resp.json()
        except Exception:  # noqa: BLE001
            body = {"_text": (resp.text or "")[:300]}
        image_rows.append(
            {
                "params": params,
                "http_status": resp.status_code,
                "summary": summarize_body(body),
            }
        )
        print("image_variant", params, resp.status_code, summarize_body(body).get("success"))

    out = {"catId": CAT_ID, "referer": REFERER, "rows": rows, "image_variants": image_rows}
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
