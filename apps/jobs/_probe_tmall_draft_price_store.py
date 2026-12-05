# -*- coding: utf-8 -*-
"""临时：定位发布页一口价控件/数据源，写值后存草稿抓包。"""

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
OUT = ROOT / "logs" / "tmall_draft_price_store_probe.json"
SHOT = ROOT / "logs" / "tmall_publish_draft_ui.png"


def main() -> int:
    load_envs("tmall")
    captured: list[dict] = []
    result: dict = {"publish_url": PUBLISH_URL}

    with launch_tmall_page(keep_open=True) as page:

        def on_request(request):
            try:
                url = request.url or ""
                if "submit.htm" not in url:
                    return
                post = request.post_data or ""
                parsed = parse_qs(post) if post else {}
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
                        "post_preview": post[:2000],
                    }
                )
                print("REQ", sorted(parsed.keys()), "bx", request.headers.get("bx-v"))
            except Exception:  # noqa: BLE001
                return

        def on_response(response):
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
                        "preview": (text or "")[:2500],
                    }
                )
                print("RESP", response.status, captured[-1]["top_keys"], "html=", captured[-1]["is_html"])
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_request)
        page.on("response", on_response)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(3000)
            page.screenshot(path=str(SHOT), full_page=False)
            result["screenshot"] = str(SHOT)

            info = page.evaluate(
                """() => {
                  // 1) 文本含一口价的节点
                  const all = Array.from(document.querySelectorAll('*'));
                  const priceNodes = [];
                  for (const el of all) {
                    if (el.children && el.children.length > 3) continue;
                    const t = (el.innerText || '').trim();
                    if (t === '一口价' || t === '商品数量' || t === '标题' || t === '宝贝标题') {
                      priceNodes.push({
                        tag: el.tagName,
                        cls: (el.className||'').toString().slice(0,80),
                        parentCls: (el.parentElement && el.parentElement.className||'').toString().slice(0,80),
                      });
                    }
                  }
                  // 2) input 抽样
                  const inputs = Array.from(document.querySelectorAll('input')).slice(0, 80).map(i => ({
                    type: i.type,
                    name: i.name,
                    id: i.id,
                    ph: i.placeholder,
                    val: i.value,
                    aria: i.getAttribute('aria-label'),
                    cls: (i.className||'').toString().slice(0,70),
                    visible: !!(i.offsetWidth || i.offsetHeight),
                  }));
                  // 3) models 是否可写并回读
                  const fv = (window.Json && window.Json.models && window.Json.models.formValues) || {};
                  fv.price = 99;
                  fv.quantity = 1;
                  const g = (window.Json && window.Json.models && window.Json.models.global) || {};
                  // 4) 找可能的 store
                  const storeKeys = Object.keys(window).filter(k =>
                    /store|model|gpf|sell|icmp|form/i.test(k)
                  ).slice(0, 50);
                  return {
                    priceNodes: priceNodes.slice(0, 20),
                    inputs_sample: inputs.filter(x => x.visible).slice(0, 40),
                    fv_price_after: fv.price,
                    fv_quantity_after: fv.quantity,
                    storeKeys,
                    hasJsonModels: !!(window.Json && window.Json.models),
                  };
                }"""
            )
            result["dom_info"] = info
            print(
                "priceNodes",
                info.get("priceNodes"),
                "visible_inputs",
                len((info.get("inputs_sample") or [])),
            )
            print("storeKeys", info.get("storeKeys"))
            print("inputs", json.dumps(info.get("inputs_sample"), ensure_ascii=False)[:1000])

            # 尝试用 Playwright get_by_text 点到一口价再 Tab 到 input
            try:
                page.get_by_text("一口价", exact=True).first.scroll_into_view_if_needed(timeout=3000)
                page.wait_for_timeout(400)
            except Exception as exc:  # noqa: BLE001
                print("scroll_price_fail", exc)

            # 在一口价文本附近找 input：用 bounding box
            filled = page.evaluate(
                """() => {
                  const label = Array.from(document.querySelectorAll('*')).find(el =>
                    (el.innerText || '').trim() === '一口价' && el.children.length <= 1
                  );
                  if (!label) return {ok:false, reason:'no_label'};
                  const root = label.closest('[class*=\"form\"]') || label.parentElement || label;
                  const scope = root.parentElement || root;
                  const input = scope.querySelector('input:not([type=hidden])');
                  if (!input) {
                    // 扩大搜索：同区块后续 input
                    let n = label.parentElement;
                    for (let i=0;i<6 && n;i++, n=n.parentElement) {
                      const ins = n.querySelectorAll('input:not([type=hidden])');
                      if (ins.length) {
                        const target = ins[0];
                        target.focus();
                        target.value = '99.00';
                        target.dispatchEvent(new InputEvent('input', {bubbles:true, data:'99.00'}));
                        target.dispatchEvent(new Event('change', {bubbles:true}));
                        return {ok:true, via:'ancestor', value: target.value, cls: (target.className||'').toString().slice(0,80)};
                      }
                    }
                    return {ok:false, reason:'no_input_near_label'};
                  }
                  input.focus();
                  input.value = '99.00';
                  input.dispatchEvent(new InputEvent('input', {bubbles:true, data:'99.00'}));
                  input.dispatchEvent(new Event('change', {bubbles:true}));
                  return {ok:true, via:'scope', value: input.value, cls:(input.className||'').toString().slice(0,80)};
                }"""
            )
            result["filled_price"] = filled
            print("filled_price", filled)

            # 数量同理
            filled_q = page.evaluate(
                """() => {
                  const label = Array.from(document.querySelectorAll('*')).find(el =>
                    (el.innerText || '').trim() === '商品数量' && el.children.length <= 2
                  );
                  if (!label) return {ok:false, reason:'no_label'};
                  let n = label.parentElement;
                  for (let i=0;i<6 && n;i++, n=n.parentElement) {
                    const ins = n.querySelectorAll('input:not([type=hidden])');
                    if (ins.length) {
                      const target = ins[0];
                      target.focus();
                      target.value = '1';
                      target.dispatchEvent(new InputEvent('input', {bubbles:true, data:'1'}));
                      target.dispatchEvent(new Event('change', {bubbles:true}));
                      return {ok:true, value:target.value};
                    }
                  }
                  return {ok:false, reason:'no_input'};
                }"""
            )
            result["filled_qty"] = filled_q
            print("filled_qty", filled_q)

            # 若原生 value 写不进受控组件，用键盘
            if not (filled or {}).get("ok"):
                try:
                    loc = page.get_by_text("一口价", exact=True).first
                    box = loc.bounding_box()
                    if box:
                        page.mouse.click(box["x"] + box["width"] + 40, box["y"] + box["height"] / 2)
                        page.keyboard.type("99.00", delay=40)
                        result["keyboard_price"] = True
                        print("keyboard_price typed")
                except Exception as exc:  # noqa: BLE001
                    result["keyboard_price_error"] = str(exc)
                    print("keyboard_price_fail", exc)

            click = page.evaluate(
                """() => {
                  const buttons = Array.from(document.querySelectorAll('button'));
                  const hits = buttons.filter(b => /保存草稿|草稿保存/.test((b.innerText || '').trim()));
                  return hits.map(hit => {
                    hit.classList.remove('hidden');
                    hit.style.cssText = 'display:inline-block!important;visibility:visible!important;opacity:1!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                    hit.removeAttribute('disabled');
                    hit.click();
                    return (hit.innerText||'').trim();
                  });
                }"""
            )
            result["force_click"] = click
            print("force_click", click)

            for i in range(30):
                page.wait_for_timeout(400)
                if any(c.get("phase") == "response" for c in captured):
                    break
                if i in (6, 14, 22):
                    toast = page.evaluate(
                        """() => [...new Set(Array.from(document.querySelectorAll(
                          '.next-message, .next-message-content, .next-message-title'
                        )).map(n => (n.innerText||'').trim()).filter(t => t && t.length < 40))].slice(0,10)"""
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
