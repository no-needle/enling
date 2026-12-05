# -*- coding: utf-8 -*-
"""临时：点「存草稿」或页内 XHR 打 submit.htm，抓真实请求/响应（含百侠）。

策略：
1. 先试 XMLHttpRequest（百侠常 hook fetch，XHR 偶发可过）
2. 再点草稿按钮，监听 submit.htm
3. 若前端校验拦住，则用页内已有 request 配置 + 运行时签名函数（若暴露）兜底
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

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_draft_click_probe.json"


def main() -> int:
    load_envs("tmall")
    result: dict = {"publish_url": PUBLISH_URL}
    captured: list[dict] = []

    with launch_tmall_page(keep_open=True) as page:
        def on_request(request):
            try:
                url = request.url or ""
                if "submit.htm" not in url and "draftSubmit" not in url:
                    return
                post = request.post_data or ""
                form_keys = []
                try:
                    form_keys = sorted(parse_qs(post).keys())
                except Exception:  # noqa: BLE001
                    pass
                captured.append(
                    {
                        "phase": "request",
                        "method": request.method,
                        "url": url[:500],
                        "path": urlparse(url).path,
                        "form_keys": form_keys,
                        "post_preview": post[:1200],
                        "post_len": len(post),
                        "headers": {
                            k: request.headers.get(k)
                            for k in (
                                "content-type",
                                "x-requested-with",
                                "bx-v",
                                "f-refer",
                                "referer",
                            )
                            if request.headers.get(k)
                        },
                    }
                )
            except Exception:  # noqa: BLE001
                return

        def on_response(response):
            try:
                url = response.url or ""
                if "submit.htm" not in url and "draftSubmit" not in url:
                    return
                text = ""
                try:
                    text = response.text()
                except Exception:  # noqa: BLE001
                    text = ""
                body = None
                try:
                    body = response.json()
                except Exception:  # noqa: BLE001
                    pass
                captured.append(
                    {
                        "phase": "response",
                        "status": response.status,
                        "url": url[:500],
                        "mime": (response.headers or {}).get("content-type"),
                        "top_keys": sorted(body.keys())[:40] if isinstance(body, dict) else [],
                        "success": body.get("success") if isinstance(body, dict) else None,
                        "preview": (text or "")[:2000],
                    }
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_request)
        page.on("response", on_response)

        page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
        page.wait_for_timeout(2500)
        result["final_url"] = page.url

        # A) 页内 XHR 软探
        xhr = page.evaluate(
            """async () => {
              const safeStringify = (obj) => {
                const seen = new WeakSet();
                return JSON.stringify(obj, (k, v) => {
                  if (typeof v === 'object' && v !== null) {
                    if (seen.has(v)) return undefined;
                    seen.add(v);
                  }
                  if (typeof v === 'function' || typeof v === 'undefined') return undefined;
                  return v;
                });
              };
              try {
                const j = window.Json || {};
                const g = (j.models && j.models.global) || {};
                const fv = (j.models && j.models.formValues) || {};
                const params = new URLSearchParams();
                params.set('catId', String(g.catId || ''));
                params.set('itemId', String(g.id || ''));
                params.set('jsonBody', safeStringify(fv) || '{}');
                if (g.dbDraftId) params.set('dbDraftId', String(g.dbDraftId));
                const text = await new Promise((resolve, reject) => {
                  const xhr = new XMLHttpRequest();
                  xhr.open('POST', '/tmall/submit.htm?submitType=draft', true);
                  xhr.setRequestHeader('content-type', 'application/x-www-form-urlencoded; charset=UTF-8');
                  xhr.setRequestHeader('x-requested-with', 'XMLHttpRequest');
                  xhr.withCredentials = true;
                  xhr.onload = () => resolve(xhr.responseText || '');
                  xhr.onerror = () => reject(new Error('xhr_error_' + xhr.status));
                  xhr.send(params.toString());
                });
                let json = null;
                try { json = JSON.parse(text); } catch (e) {}
                return {
                  ok: true,
                  top_keys: json ? Object.keys(json).slice(0, 40) : [],
                  success: json && json.success,
                  is_html: /^\\s*</.test(text),
                  preview: text.slice(0, 1500),
                };
              } catch (e) {
                return {ok: false, error: String(e && e.stack || e)};
              }
            }"""
        )
        result["xhr_probe"] = xhr
        print(
            "xhr",
            xhr.get("ok"),
            "keys=",
            xhr.get("top_keys"),
            "html=",
            xhr.get("is_html"),
            "err=",
            str(xhr.get("error"))[:120],
        )

        # B) 找草稿按钮并点击
        btn_info = page.evaluate(
            """() => {
              const texts = [];
              const nodes = Array.from(document.querySelectorAll('button, a, span, div'));
              const hits = [];
              for (const el of nodes) {
                const t = (el.innerText || el.textContent || '').trim();
                if (!t) continue;
                if (/草稿|存为草稿|保存草稿|暂存/.test(t) && t.length < 20) {
                  hits.push({
                    tag: el.tagName,
                    text: t.slice(0, 40),
                    cls: (el.className || '').toString().slice(0, 80),
                    id: el.id || null,
                  });
                }
              }
              // 也看 data / aria
              return {hits: hits.slice(0, 20), totalNodes: nodes.length};
            }"""
        )
        result["draft_buttons"] = btn_info
        print("draft_buttons", btn_info.get("hits"))

        clicked = False
        for sel in (
            "text=存草稿",
            "text=保存草稿",
            "text=存为草稿",
            "text=草稿",
        ):
            try:
                loc = page.locator(sel).first
                if loc.count() == 0:
                    continue
                loc.click(timeout=3000)
                clicked = True
                print("clicked", sel)
                break
            except Exception as exc:  # noqa: BLE001
                print("click_fail", sel, exc)
        result["clicked"] = clicked

        # 等网络
        for _ in range(16):
            page.wait_for_timeout(400)
            if any(c.get("phase") == "response" for c in captured):
                break

        # C) 若没抓到，尝试触发 request.draftSubmit 事件总线（若存在）
        if not any("submit.htm" in (c.get("url") or "") for c in captured):
            bus = page.evaluate(
                """() => {
                  const keys = Object.keys(window).filter(k =>
                    /sell|gpf|icmp|bridge|event|emitter/i.test(k)
                  ).slice(0, 40);
                  return {windowKeys: keys, hasJson: !!window.Json};
                }"""
            )
            result["runtime_bus"] = bus
            print("bus", bus)

        result["captured"] = captured
        print("captured", len(captured))
        for c in captured:
            print(
                c.get("phase"),
                c.get("status") or c.get("method"),
                c.get("form_keys") or c.get("top_keys"),
                (c.get("preview") or c.get("post_preview") or "")[:120],
            )

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
