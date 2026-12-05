# -*- coding: utf-8 -*-
"""临时：在 automation Chrome 中打开 publish.htm，监听 response 抓接口。"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402
from tmall.session.import_cookies import import_browser_session  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_publish_cdp_probe.json"
KEEP = re.compile(
    r"sell\.publish\.tmall\.com|asyncOpt|upload|mtop\.|media|image|file",
    re.I,
)


def main() -> int:
    load_envs("tmall")
    seen: dict[str, dict] = {}
    final = ""
    path = None
    cookie_n = 0

    with launch_tmall_page(keep_open=True) as page:

        def on_response(response):
            try:
                url = response.url or ""
                if not KEEP.search(url):
                    return
                parsed = urlparse(url)
                qs = parse_qs(parsed.query)
                opt = (qs.get("optType") or [None])[0]
                key = f"{response.request.method}|{response.status}|{parsed.path}|{opt}"
                if key in seen:
                    return
                entry = {
                    "method": response.request.method,
                    "url": url[:400],
                    "path": parsed.path,
                    "optType": opt,
                    "status": response.status,
                    "resource": response.request.resource_type,
                    "mime": (response.headers or {}).get("content-type", ""),
                }
                try:
                    if "json" in (entry["mime"] or "") or "asyncOpt" in url:
                        body = response.json()
                        if isinstance(body, dict):
                            entry["success"] = body.get("success")
                            entry["sessionExpired"] = body.get("sessionExpired")
                            entry["top_keys"] = sorted(body.keys())[:20]
                            data = body.get("data")
                            if isinstance(data, dict):
                                entry["data_name"] = data.get("name") or data.get(
                                    "uiType"
                                )
                                entry["data_keys"] = sorted(data.keys())[:30]
                except Exception:  # noqa: BLE001
                    pass
                seen[key] = entry
            except Exception:  # noqa: BLE001
                return

        page.on("response", on_response)
        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
        except Exception as exc:  # noqa: BLE001
            print("goto_warn", exc)
        final = page.url
        # 等异步请求
        for _ in range(20):
            page.wait_for_timeout(500)
        try:
            page.mouse.wheel(0, 1600)
            page.wait_for_timeout(2500)
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)

        try:
            path, payload = import_browser_session()
            cookie_n = len(payload.get("cookies") or [])
            print("session_refreshed", cookie_n)
        except Exception as exc:  # noqa: BLE001
            print("session_refresh_fail", exc)

    rows = list(seen.values())
    opt_types = sorted({r.get("optType") for r in rows if r.get("optType")})
    out = {
        "final_url": final,
        "publish_url": PUBLISH_URL,
        "session_path": str(path) if path else None,
        "cookie_n": cookie_n,
        "count": len(rows),
        "optTypes": opt_types,
        "rows": rows,
    }
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("final", final)
    print("count", len(rows), "optTypes", opt_types)
    for r in rows:
        if r.get("optType") or re.search(r"upload|image|media", r.get("path") or "", re.I):
            print(
                r.get("method"),
                r.get("status"),
                r.get("optType"),
                r.get("success"),
                r.get("sessionExpired"),
                r.get("data_name"),
                r.get("path"),
            )
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
