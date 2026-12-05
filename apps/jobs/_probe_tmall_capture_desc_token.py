# -*- coding: utf-8 -*-
"""探索：打开详情编辑页，只抓 GetToken / commit 请求形态（不填表、不点上架）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

OUT = ROOT / "logs" / "tmall_desc_token_capture.json"


def main() -> int:
    load_envs("tmall")
    from tmall.browser.runtime import launch_tmall_page
    from tmall.client import TmallClient
    from tmall.publish.schema import fetch_publish_schema

    client = TmallClient()
    client.load_session()
    schema = fetch_publish_schema(client, "121414004")
    g = schema.get("global") or {}
    item_id = str(g.get("id") or "")
    panel = (
        f"https://sell.xiangqing.taobao.com/new_user_panel.htm"
        f"?isAdescription=1&catId=121414004&itemId={item_id}&clientType=1&isV3=true"
    )

    captured = []

    with launch_tmall_page() as page:

        def on_req(request):
            url = request.url or ""
            if not any(
                x in url
                for x in (
                    "GetToken",
                    "commit_item_description",
                    "media_upload",
                    "xiangqing",
                    "wangpu",
                )
            ):
                return
            entry = {
                "phase": "request",
                "method": request.method,
                "url": url[:500],
                "headers": {
                    k: request.headers.get(k)
                    for k in (
                        "content-type",
                        "referer",
                        "origin",
                        "x-requested-with",
                        "bx-v",
                    )
                },
                "post": (request.post_data or "")[:800],
            }
            captured.append(entry)
            print("REQ", request.method, urlparse(url).path, flush=True)

        def on_resp(response):
            url = response.url or ""
            if not any(
                x in url for x in ("GetToken", "commit_item_description", "media_upload")
            ):
                return
            try:
                text = response.text()
            except Exception:
                text = ""
            try:
                body = response.json()
            except Exception:
                body = None
            captured.append(
                {
                    "phase": "response",
                    "status": response.status,
                    "url": url[:500],
                    "body": body if isinstance(body, dict) else None,
                    "preview": (text or "")[:500],
                }
            )
            print("RESP", response.status, urlparse(url).path, flush=True)

        page.on("request", on_req)
        page.on("response", on_resp)
        page.goto(panel, wait_until="load", timeout=60_000)
        page.wait_for_timeout(5000)
        # 也打开发布页让详情 iframe 自己加载
        page.goto(schema.get("publish_url"), wait_until="load", timeout=60_000)
        page.wait_for_timeout(6000)

    OUT.write_text(
        json.dumps(
            {"item_id": item_id, "panel": panel, "captured": captured},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print("wrote", OUT, "n=", len(captured), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
