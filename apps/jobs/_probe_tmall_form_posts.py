# -*- coding: utf-8 -*-
"""临时：浏览器加载 publish.htm，抓 POST /tmall/asyncOpt|asyncQuery 正文摘要。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_form_post_probe.json"


def _opt_from_url(url: str) -> str | None:
    qs = parse_qs(urlparse(url).query)
    return (qs.get("optType") or [None])[0]


def main() -> int:
    load_envs("tmall")
    rows: list[dict] = []

    with launch_tmall_page(keep_open=True) as page:

        def on_request(request):
            try:
                url = request.url or ""
                if "/tmall/async" not in url and "asyncOpt" not in url:
                    return
                if request.method not in ("POST", "GET"):
                    return
                post = request.post_data
                entry = {
                    "phase": "request",
                    "method": request.method,
                    "url": url[:400],
                    "path": urlparse(url).path,
                    "optType": _opt_from_url(url),
                    "post_preview": (post or "")[:800],
                    "resource": request.resource_type,
                }
                # post 可能是 JSON
                if post:
                    try:
                        body = json.loads(post)
                        if isinstance(body, dict):
                            entry["post_keys"] = sorted(body.keys())[:40]
                            entry["post_optType"] = body.get("optType")
                            entry["post_catId"] = body.get("catId")
                    except Exception:  # noqa: BLE001
                        # form 编码
                        try:
                            form = parse_qs(post)
                            entry["post_form_keys"] = sorted(form.keys())[:40]
                            if "optType" in form:
                                entry["post_optType"] = form["optType"][0]
                        except Exception:  # noqa: BLE001
                            pass
                rows.append(entry)
            except Exception:  # noqa: BLE001
                return

        def on_response(response):
            try:
                url = response.url or ""
                if "/tmall/async" not in url and "asyncOpt" not in url and "upload" not in url.lower():
                    return
                entry = {
                    "phase": "response",
                    "method": response.request.method,
                    "url": url[:400],
                    "path": urlparse(url).path,
                    "optType": _opt_from_url(url),
                    "status": response.status,
                    "mime": (response.headers or {}).get("content-type", ""),
                }
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        entry["success"] = body.get("success")
                        entry["sessionExpired"] = body.get("sessionExpired")
                        entry["top_keys"] = sorted(body.keys())[:25]
                        data = body.get("data")
                        if isinstance(data, dict):
                            entry["data_name"] = data.get("name") or data.get("uiType")
                            entry["data_keys"] = sorted(data.keys())[:40]
                            # 属性/组件粗粒度
                            for key in ("dataSource", "props", "fields", "components", "models"):
                                if isinstance(data.get(key), list):
                                    entry[f"{key}_len"] = len(data[key])
                        elif isinstance(data, list):
                            entry["data_list_len"] = len(data)
                except Exception:  # noqa: BLE001
                    entry["body_note"] = "no_json"
                rows.append(entry)
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_request)
        page.on("response", on_response)
        page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
        # 等待首屏 schema
        for _ in range(30):
            page.wait_for_timeout(400)
        # 滚动触发懒加载图片/运费区块
        for y in (800, 1600, 2400, 3200):
            try:
                page.evaluate(f"window.scrollTo(0, {y})")
                page.wait_for_timeout(1200)
            except Exception:  # noqa: BLE001
                break
        time.sleep(2)
        final = page.url

    # 汇总 optType
    opts = sorted(
        {
            r.get("post_optType") or r.get("optType")
            for r in rows
            if r.get("post_optType") or r.get("optType")
        }
    )
    success_opts = sorted(
        {
            r.get("optType") or r.get("post_optType")
            for r in rows
            if r.get("phase") == "response" and r.get("success") is True
        }
    )
    out = {
        "final_url": final,
        "count": len(rows),
        "optTypes": opts,
        "success_optTypes": success_opts,
        "rows": rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("final", final)
    print("optTypes", opts)
    print("success", success_opts)
    for r in rows:
        if r.get("phase") != "response":
            continue
        print(
            r.get("method"),
            r.get("status"),
            r.get("optType") or r.get("post_optType"),
            "ok=",
            r.get("success"),
            "name=",
            r.get("data_name"),
            "keys=",
            (r.get("data_keys") or [])[:6],
            r.get("path"),
        )
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
