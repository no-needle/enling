# -*- coding: utf-8 -*-
"""临时：经 __SELL_STATE__.setState 写一口价后存草稿，抓 submit.htm。"""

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
OUT = ROOT / "logs" / "tmall_draft_sellstate_probe.json"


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
                            k: (v[0][:150] if v else "")
                            for k, v in parsed.items()
                            if k != "jsonBody"
                        },
                        "jsonBody_len": len((parsed.get("jsonBody") or [""])[0]),
                        "bx-v": request.headers.get("bx-v"),
                        "f-refer": request.headers.get("f-refer"),
                        "content-type": request.headers.get("content-type"),
                        "post_preview": post[:2200],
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
                        "mime": (response.headers or {}).get("content-type"),
                        "location": (response.headers or {}).get("location"),
                        "top_keys": sorted(body.keys())[:50] if isinstance(body, dict) else [],
                        "success": body.get("success") if isinstance(body, dict) else None,
                        "messages": (
                            (
                                body.get("messages")
                                or body.get("message")
                                or body.get("errorMsg")
                                or body.get("msg")
                            )
                            if isinstance(body, dict)
                            else None
                        ),
                        "is_html": bool(text and text.lstrip().startswith("<")),
                        "preview": (text or "")[:3000],
                    }
                )
                print(
                    "RESP",
                    response.status,
                    captured[-1]["top_keys"],
                    "ok=",
                    captured[-1]["success"],
                    "html=",
                    captured[-1]["is_html"],
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_request)
        page.on("response", on_response)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(2500)

            state_info = page.evaluate(
                """() => {
                  const st = window.__SELL_STATE__;
                  if (!st || typeof st.getState !== 'function') {
                    return {ok:false, reason:'no_sell_state'};
                  }
                  const before = st.getState();
                  const keys = before && typeof before === 'object' ? Object.keys(before).slice(0, 60) : [];
                  // 常见：formValues 在根或 models 下
                  const fv =
                    (before && before.formValues) ||
                    (before && before.models && before.models.formValues) ||
                    null;
                  return {
                    ok: true,
                    rootKeys: keys,
                    hasFormValues: !!fv,
                    priceBefore: fv && fv.price,
                    quantityBefore: fv && fv.quantity,
                    sample: fv ? {
                      title: fv.title,
                      price: fv.price,
                      quantity: fv.quantity,
                      keyProp: fv.keyProp,
                    } : null,
                  };
                }"""
            )
            result["state_before"] = state_info
            print("state_before", json.dumps(state_info, ensure_ascii=False)[:600])

            patched = page.evaluate(
                """() => {
                  const st = window.__SELL_STATE__;
                  const before = st.getState() || {};
                  // 兼容不同挂载点
                  const paths = [];
                  const patchFv = (fv) => {
                    if (!fv || typeof fv !== 'object') return false;
                    fv.price = 99;
                    fv.quantity = 1;
                    fv.title = fv.title && String(fv.title).length ? fv.title : ('探针草稿勿上架' + Date.now().toString().slice(-4));
                    fv.keyProp = fv.keyProp || {};
                    if (!fv.keyProp['p-20000']) {
                      fv.keyProp['p-20000'] = {value: 129665155, text: '哇爱'};
                    }
                    return true;
                  };
                  let changed = false;
                  if (before.formValues) {
                    changed = patchFv(before.formValues) || changed;
                    paths.push('formValues');
                  }
                  if (before.models && before.models.formValues) {
                    changed = patchFv(before.models.formValues) || changed;
                    paths.push('models.formValues');
                  }
                  // 也写 window.Json
                  if (window.Json && window.Json.models && window.Json.models.formValues) {
                    changed = patchFv(window.Json.models.formValues) || changed;
                    paths.push('Json.models.formValues');
                  }
                  // setState 触发刷新
                  try {
                    if (before.formValues) {
                      st.setState({ formValues: { ...before.formValues, price: 99, quantity: 1 } });
                      paths.push('setState.formValues');
                    } else {
                      st.setState(before);
                      paths.push('setState.root');
                    }
                  } catch (e) {
                    paths.push('setState_error:' + String(e));
                  }
                  const after = st.getState() || {};
                  const fv2 = after.formValues || (after.models && after.models.formValues) || {};
                  return {
                    changed,
                    paths,
                    priceAfter: fv2.price,
                    quantityAfter: fv2.quantity,
                    titleAfter: fv2.title,
                    rootKeysAfter: Object.keys(after).slice(0, 40),
                  };
                }"""
            )
            result["patched"] = patched
            print("patched", patched)

            # GlobalStore.engine 也许能 set
            gs = page.evaluate(
                """() => {
                  try {
                    const gs = window.GlobalStore || {};
                    const eng = gs.engine;
                    const out = {
                      engineType: typeof eng,
                      engineKeys: eng && typeof eng === 'object' ? Object.keys(eng).slice(0, 40) : [],
                      methods: eng && typeof eng === 'object'
                        ? Object.keys(eng).filter(k => typeof eng[k] === 'function').slice(0, 40)
                        : [],
                    };
                    // 尝试常见 API
                    if (eng && typeof eng.setModelValue === 'function') {
                      eng.setModelValue('price', 99);
                      eng.setModelValue('quantity', 1);
                      out.used = 'setModelValue';
                    } else if (eng && typeof eng.setData === 'function') {
                      eng.setData({price: 99, quantity: 1});
                      out.used = 'setData';
                    } else if (eng && typeof eng.set === 'function') {
                      eng.set('price', 99);
                      out.used = 'set';
                    }
                    return out;
                  } catch (e) {
                    return {error: String(e)};
                  }
                }"""
            )
            result["global_store"] = gs
            print("global_store", gs)

            click = page.evaluate(
                """() => {
                  const buttons = Array.from(document.querySelectorAll('button'));
                  const hits = buttons.filter(b => /保存草稿|草稿保存/.test((b.innerText || '').trim()));
                  return hits.map(hit => {
                    hit.classList.remove('hidden');
                    hit.style.cssText = 'display:inline-block!important;visibility:visible!important;opacity:1!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                    hit.removeAttribute('disabled');
                    hit.click();
                    return (hit.innerText || '').trim();
                  });
                }"""
            )
            result["force_click"] = click
            print("force_click", click)

            for i in range(35):
                page.wait_for_timeout(400)
                if any(c.get("phase") == "response" for c in captured):
                    break
                if i in (6, 14, 24):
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
