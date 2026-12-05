# -*- coding: utf-8 -*-
"""临时：打开 publish.htm，监听 XHR，抓 schema / 传图相关 asyncOpt。

用法（仓库根，需 automation Chrome CDP 已登录）::

    python apps/jobs/_probe_tmall_publish_form.py
"""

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
from tmall.client import TmallClient  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_publish_form_probe.json"
INTERESTING = re.compile(
    r"asyncOpt|upload|image|media|schema|draft|submit|freight|template|mtop",
    re.I,
)


def _summarize_url(url: str) -> dict:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    flat = {k: (v[0] if len(v) == 1 else v) for k, v in qs.items()}
    return {
        "host": parsed.hostname,
        "path": parsed.path,
        "optType": flat.get("optType"),
        "query_keys": sorted(flat.keys()),
        "url": url[:300],
    }


def probe_http_publish_html() -> dict:
    """先用 Session GET publish.htm，从 HTML 里抠疑似接口线索。"""
    client = TmallClient()
    client.load_session()
    resp = client.get(PUBLISH_URL, allow_redirects=True)
    text = resp.text or ""
    async_opts = sorted(set(re.findall(r"optType[=:][\"]?([A-Za-z0-9_]+)", text)))
    paths = sorted(
        set(
            re.findall(
                r"https?://sell\.publish\.tmall\.com(/[A-Za-z0-9_./?=&%-]+)",
                text,
            )
        )
    )[:40]
    router_hits = sorted(
        set(re.findall(r"/router/asyncOpt\.htm[^\"'\s]*", text))
    )[:40]
    return {
        "http_status": resp.status_code,
        "final_url": str(resp.url),
        "content_type": resp.headers.get("content-type", ""),
        "looks_like_login": client.looks_like_login_page(text, str(resp.url)),
        "html_len": len(text),
        "optType_in_html": async_opts[:50],
        "router_asyncOpt_in_html": router_hits,
        "publish_host_paths_sample": paths,
        "body_preview": text[:400].replace("\n", " "),
    }


def probe_browser_xhr(*, wait_sec: float = 12.0) -> dict:
    """CDP 打开发布页，收集 XHR/Fetch。"""
    load_envs("tmall")
    events: list[dict] = []

    with launch_tmall_page(keep_open=True) as page:
        context = page.context

        def on_response(response):
            try:
                url = response.url or ""
                if not INTERESTING.search(url):
                    return
                req = response.request
                resource = getattr(req, "resource_type", "") or ""
                if resource not in ("xhr", "fetch", "other", ""):
                    # 仍保留带 asyncOpt 的
                    if "asyncOpt" not in url and "upload" not in url.lower():
                        return
                entry = {
                    **_summarize_url(url),
                    "method": req.method,
                    "resource_type": resource,
                    "status": response.status,
                }
                # 尝试读 JSON 摘要（限制大小）
                try:
                    ctype = (response.headers or {}).get("content-type", "")
                    if "json" in ctype or "asyncOpt" in url:
                        body = response.json()
                        if isinstance(body, dict):
                            data = body.get("data")
                            entry["success"] = body.get("success")
                            entry["top_keys"] = sorted(body.keys())
                            if isinstance(data, dict):
                                entry["data_keys"] = sorted(data.keys())[:40]
                                entry["data_name"] = data.get("name") or data.get(
                                    "uiType"
                                )
                            elif isinstance(data, list):
                                entry["data_list_len"] = len(data)
                        else:
                            entry["json_type"] = type(body).__name__
                except Exception:  # noqa: BLE001
                    entry["body_note"] = "json_unparsed"
                events.append(entry)
            except Exception:  # noqa: BLE001
                return

        page.on("response", on_response)
        page.goto(PUBLISH_URL, wait_until="domcontentloaded", timeout=60_000)
        # 等异步 schema / 组件请求落定
        deadline = time.time() + float(wait_sec)
        while time.time() < deadline:
            page.wait_for_timeout(500)

        # 再点一下页面空白处，触发可能的懒加载
        try:
            page.mouse.click(200, 200)
            page.wait_for_timeout(2000)
        except Exception:  # noqa: BLE001
            pass

        final_url = page.url

    # 去重：path+optType+method
    seen = set()
    unique = []
    for item in events:
        key = (
            item.get("method"),
            item.get("path"),
            item.get("optType"),
            item.get("status"),
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    opt_types = sorted(
        {x.get("optType") for x in unique if x.get("optType")}
    )
    uploadish = [
        x
        for x in unique
        if x.get("path")
        and re.search(r"upload|image|media|pic|file", x["path"], re.I)
    ]
    return {
        "publish_url": PUBLISH_URL,
        "final_url": final_url,
        "xhr_count": len(events),
        "unique_count": len(unique),
        "optTypes": opt_types,
        "upload_related": uploadish,
        "xhr": unique,
    }


def main() -> int:
    html = probe_http_publish_html()
    print(
        "html",
        html.get("http_status"),
        "loginish",
        html.get("looks_like_login"),
        "optTypes",
        html.get("optType_in_html")[:20],
    )
    browser = probe_browser_xhr()
    print("xhr unique", browser.get("unique_count"), "optTypes", browser.get("optTypes"))
    for item in browser.get("xhr") or []:
        print(
            item.get("method"),
            item.get("status"),
            item.get("optType") or "-",
            item.get("path"),
            item.get("data_name") or "",
        )
    out = {"html": html, "browser": browser, "catId": CAT_ID}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
