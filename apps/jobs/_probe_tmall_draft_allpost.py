# -*- coding: utf-8 -*-
"""临时：写 formValues + 组件 value 后点草稿，监听全部 publish 域 POST，并读 formError。"""

from __future__ import annotations

import json
import sys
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
OUT = ROOT / "logs" / "tmall_draft_allpost_probe.json"


def main() -> int:
    load_envs("tmall")
    captured: list[dict] = []
    result: dict = {"publish_url": PUBLISH_URL}

    with launch_tmall_page(keep_open=True) as page:

        def on_req(request):
            try:
                url = request.url or ""
                if request.method != "POST":
                    return
                if "sell.publish.tmall.com" not in url and "xiangqing" not in url:
                    return
                post = request.post_data or ""
                ctype = request.headers.get("content-type") or ""
                parsed = (
                    parse_qs(post)
                    if post and "application/x-www-form" in ctype
                    else {}
                )
                entry = {
                    "phase": "request",
                    "path": urlparse(url).path,
                    "url": url[:220],
                    "form_keys": sorted(parsed.keys())[:40],
                    "bx-v": request.headers.get("bx-v"),
                    "post_len": len(post),
                }
                if "submit.htm" in url:
                    entry["form_scalar"] = {
                        k: (v[0][:120] if v else "")
                        for k, v in parsed.items()
                        if k != "jsonBody"
                    }
                    entry["jsonBody_len"] = len((parsed.get("jsonBody") or [""])[0])
                    entry["post_preview"] = post[:2200]
                captured.append(entry)
                print("POST", entry["path"], entry["form_keys"] or entry["post_len"])
            except Exception:  # noqa: BLE001
                return

        def on_resp(response):
            try:
                url = response.url or ""
                if "submit.htm" not in url:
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
                        "top_keys": sorted(body.keys())[:40] if isinstance(body, dict) else [],
                        "success": body.get("success") if isinstance(body, dict) else None,
                        "is_html": bool(text and text.lstrip().startswith("<")),
                        "preview": (text or "")[:3000],
                    }
                )
                print(
                    "SUBMIT RESP",
                    response.status,
                    captured[-1]["top_keys"],
                    "ok=",
                    captured[-1]["success"],
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_req)
        page.on("response", on_resp)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(2500)

            diag = page.evaluate(
                """() => {
                  const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
                  const models = eng.getModels();
                  const fv = models.formValues || {};
                  const img = {
                    url: 'https://img.alicdn.com/imgextra/i4/1860852603/O1CN01qEoPMq1V6E907va5Y_!!1860852603.png'
                  };
                  fv.price = 99;
                  fv.quantity = 1;
                  fv.title = '探针草稿勿上架请删';
                  fv.shopping_title = Object.assign({}, fv.shopping_title || {}, {title: fv.title});
                  fv.keyProp = Object.assign({}, fv.keyProp || {}, {
                    'p-20000': {value: 129665155, text: '哇爱'}
                  });
                  fv.images = [img];
                  fv.mainImagesGroup = Object.assign({}, fv.mainImagesGroup || {}, {images: [img]});
                  eng.updateModels({formValues: fv});
                  for (const [name, val] of [['price', 99], ['quantity', 1], ['title', fv.title]]) {
                    const c = eng.getComponent(name);
                    if (!c) continue;
                    try {
                      const p = c.getProps() || {};
                      c.setProps(Object.assign({}, p, {value: val}));
                      if (c.emit) c.emit('change', val);
                    } catch (e) {}
                  }
                  return {
                    price: eng.getModels().formValues.price,
                    quantity: eng.getModels().formValues.quantity,
                    title: eng.getModels().formValues.title,
                    images: (eng.getModels().formValues.images || []).length,
                  };
                }"""
            )
            result["diag"] = diag
            print("diag", diag)

            page.evaluate(
                """() => {
                  for (const hit of Array.from(document.querySelectorAll('button')).filter(
                    b => /保存草稿|草稿保存/.test(b.innerText || '')
                  )) {
                    hit.classList.remove('hidden');
                    hit.style.cssText =
                      'display:inline-block!important;visibility:visible!important;opacity:1!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                    hit.click();
                  }
                }"""
            )

            snapshots = []
            for i in range(35):
                page.wait_for_timeout(400)
                if any(c.get("phase") == "response" for c in captured):
                    break
                if i in (5, 12, 20, 28):
                    err = page.evaluate(
                        """() => {
                          const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
                          const fe = (eng.getModels() || {}).formError || {};
                          const msgs = [];
                          const walk = (o, p) => {
                            if (!o || typeof o !== 'object') return;
                            if (o.message) msgs.push({path: p, message: o.message});
                            for (const [k, v] of Object.entries(o)) {
                              if (v && typeof v === 'object') walk(v, p ? p + '.' + k : k);
                            }
                          };
                          walk(fe, '');
                          const toast = [...new Set(Array.from(document.querySelectorAll(
                            '.next-message, .next-message-content, .struct-error-board'
                          )).map(n => (n.innerText || '').trim()).filter(t => t && t.length < 80))].slice(0, 15);
                          const loading = Array.from(document.querySelectorAll('button'))
                            .filter(b => /草稿/.test(b.innerText || ''))
                            .map(b => ({
                              t: (b.innerText || '').trim(),
                              cls: (b.className || '').toString().slice(0, 100),
                              disabled: b.disabled,
                            }));
                          return {formErrorMsgs: msgs.slice(0, 25), toast, loading};
                        }"""
                    )
                    snapshots.append({"i": i, **err})
                    print("snap", i, json.dumps(err, ensure_ascii=False)[:500])
            result["snapshots"] = snapshots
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
