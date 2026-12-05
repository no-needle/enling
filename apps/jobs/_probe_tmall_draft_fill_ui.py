# -*- coding: utf-8 -*-
"""临时：用 Playwright 定位填一口价/数量，强制存草稿并抓 submit.htm。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_draft_fill_ui_probe.json"


def main() -> int:
    load_envs("tmall")
    captured: list[dict] = []
    result: dict = {"publish_url": PUBLISH_URL}

    with launch_tmall_page(keep_open=True) as page:

        def on_request(request):
            try:
                url = request.url or ""
                if "submit.htm" not in url and "draftSubmit" not in url:
                    return
                post = request.post_data or ""
                parsed = {}
                try:
                    parsed = parse_qs(post)
                except Exception:  # noqa: BLE001
                    pass
                captured.append(
                    {
                        "phase": "request",
                        "url": url[:500],
                        "form_keys": sorted(parsed.keys()),
                        "form_scalar": {
                            k: (v[0][:120] if v else "")
                            for k, v in parsed.items()
                            if k != "jsonBody"
                        },
                        "jsonBody_len": len((parsed.get("jsonBody") or [""])[0]),
                        "bx-v": request.headers.get("bx-v"),
                        "f-refer": request.headers.get("f-refer"),
                        "content-type": request.headers.get("content-type"),
                        "post_preview": post[:1800],
                    }
                )
                print("REQ", sorted(parsed.keys()), "bx", request.headers.get("bx-v"))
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
                        "location": (response.headers or {}).get("location"),
                        "top_keys": sorted(body.keys())[:40] if isinstance(body, dict) else [],
                        "success": body.get("success") if isinstance(body, dict) else None,
                        "messages": (
                            body.get("messages")
                            or body.get("message")
                            or body.get("errorMsg")
                            if isinstance(body, dict)
                            else None
                        ),
                        "is_html": bool(text and text.lstrip().startswith("<")),
                        "preview": (text or "")[:2500],
                    }
                )
                print(
                    "RESP",
                    response.status,
                    captured[-1]["top_keys"],
                    "html=",
                    captured[-1]["is_html"],
                    "msg=",
                    str(captured[-1].get("messages"))[:160],
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_request)
        page.on("response", on_response)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(2500)

            # 先摸清一口价 input 的选择器
            scan = page.evaluate(
                """() => {
                  const items = [];
                  for (const item of Array.from(document.querySelectorAll('.next-form-item'))) {
                    const label = (item.querySelector('.next-form-item-label, label') || {}).innerText || '';
                    const inputs = Array.from(item.querySelectorAll('input')).map(i => ({
                      type: i.type, name: i.name, id: i.id, ph: i.placeholder, val: i.value,
                      cls: (i.className||'').toString().slice(0,60),
                    }));
                    if (/一口价|数量|标题|货号/.test(label) || inputs.length) {
                      if (/一口价|数量|标题|货号|价格/.test(label)) {
                        items.push({label: label.trim().slice(0,40), inputs});
                      }
                    }
                  }
                  return items.slice(0, 30);
                }"""
            )
            result["form_scan"] = scan
            print("scan", json.dumps(scan, ensure_ascii=False)[:800])

            fill_log = []

            def fill_by_label(label: str, value: str) -> None:
                loc = page.locator(
                    f".next-form-item:has-text('{label}') input:visible"
                ).first
                try:
                    loc.wait_for(state="visible", timeout=3000)
                    loc.click(timeout=2000)
                    loc.fill(value, timeout=3000)
                    loc.press("Tab")
                    fill_log.append({"label": label, "ok": True, "value": value})
                    print("filled", label, value)
                except Exception as exc:  # noqa: BLE001
                    fill_log.append({"label": label, "ok": False, "error": str(exc)[:160]})
                    print("fill_fail", label, exc)

            # 滚动页面帮助可见
            page.mouse.wheel(0, 1200)
            page.wait_for_timeout(500)
            fill_by_label("一口价", "99.00")
            fill_by_label("商品数量", "1")

            page.mouse.wheel(0, -2000)
            page.wait_for_timeout(400)
            fill_by_label("宝贝标题", "探针草稿勿上架请删")
            # 有的类目叫「标题」
            if not any(x.get("label") == "宝贝标题" and x.get("ok") for x in fill_log):
                fill_by_label("标题", "探针草稿勿上架请删")

            result["fill_log"] = fill_log

            click = page.evaluate(
                """() => {
                  const buttons = Array.from(document.querySelectorAll('button'));
                  const hits = buttons.filter(b => /保存草稿|草稿保存/.test((b.innerText || '').trim()));
                  return hits.map(hit => {
                    hit.classList.remove('hidden');
                    hit.style.cssText = 'display:inline-block!important;visibility:visible!important;opacity:1!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                    hit.removeAttribute('disabled');
                    hit.click();
                    return {text:(hit.innerText||'').trim(), cls:hit.className};
                  });
                }"""
            )
            result["force_click"] = click
            print("force_click", click)

            for i in range(30):
                page.wait_for_timeout(400)
                if any(c.get("phase") == "response" for c in captured):
                    break
                if i in (8, 16, 24):
                    toast = page.evaluate(
                        """() => {
                          const arr = Array.from(document.querySelectorAll(
                            '.next-message, .next-message-title, .next-message-content'
                          )).map(n => (n.innerText||'').trim()).filter(Boolean);
                          return [...new Set(arr)].filter(t => t.length < 60).slice(0, 12);
                        }"""
                    )
                    result.setdefault("toasts", []).append(toast)
                    print("toast", toast)

        except Exception as exc:  # noqa: BLE001
            result["error"] = str(exc)
            print("error", exc)
        finally:
            result["captured"] = captured
            OUT.write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print("captured", len(captured), "wrote", OUT)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
