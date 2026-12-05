# -*- coding: utf-8 -*-
"""临时：保存 publish.htm 并抽取 optType / 上传相关线索。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tmall.client import TmallClient  # noqa: E402

CAT_ID = "121414004"
URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_publish_html_schema.json"
HTML = ROOT / "logs" / "tmall_publish.htm"


def main() -> int:
    client = TmallClient()
    client.load_session()
    resp = client.get(URL, allow_redirects=True)
    text = resp.text or ""
    HTML.write_text(text, encoding="utf-8")

    opts = sorted(set(re.findall(r"optType[=:][\"]?([A-Za-z0-9_]+)", text)))
    urls = sorted(
        set(
            re.findall(
                r"https?://[^\"'\s]+(?:upload|Upload|image|Image|media|Media)[^\"'\s]*",
                text,
            )
        )
    )
    path_hits = sorted(
        set(
            re.findall(
                r"/[A-Za-z0-9_./-]*(?:asyncOpt|asyncQuery|upload|draftList)[A-Za-z0-9_./?-]*",
                text,
            )
        )
    )[:80]

    contexts = []
    for name in (
        "keyProp",
        "itemProp",
        "aiPublishImageAsyncOpt",
        "yinheWhiteBgImageGenerateAsyncOpt",
        "yinheWhiteBgImageAsyncCheckOpt",
        "refreshDeliveryTemplates",
        "skuAiBatchImportAsyncRender",
        "/tmall/asyncOpt.htm",
        "/tmall/asyncQuery.htm",
        "draftList.json",
    ):
        idx = text.find(name)
        contexts.append(
            {
                "needle": name,
                "idx": idx,
                "ctx": (
                    re.sub(r"\s+", " ", text[max(0, idx - 100) : idx + 140])[:220]
                    if idx >= 0
                    else None
                ),
            }
        )

    out = {
        "http_status": resp.status_code,
        "final_url": str(resp.url),
        "html_len": len(text),
        "optTypes": opts,
        "upload_urls_sample": urls[:40],
        "path_hits": path_hits,
        "contexts": contexts,
        "has_tmall_asyncOpt": "/tmall/asyncOpt.htm" in text,
        "has_router_asyncOpt": "/router/asyncOpt.htm" in text,
        "has_asyncQuery": "/tmall/asyncQuery.htm" in text,
        "has_draftList": "draftList.json" in text,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("html_len", len(text), "optTypes", len(opts))
    print("optTypes", opts)
    print("path_hits", path_hits[:20])
    print("upload_urls", len(urls))
    for u in urls[:15]:
        print(" ", u[:160])
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
