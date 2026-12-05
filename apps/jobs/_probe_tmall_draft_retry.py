# -*- coding: utf-8 -*-
"""临时：组件级写 title 后再点草稿，抓成功或更完整的 formError。"""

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
OUT = ROOT / "logs" / "tmall_draft_retry.json"
IMG = (
    "https://img.alicdn.com/imgextra/i4/1860852603/"
    "O1CN01qEoPMq1V6E907va5Y_!!1860852603.png"
)


def main() -> int:
    load_envs("tmall")
    captured: list[dict] = []
    result: dict = {"publish_url": PUBLISH_URL}

    with launch_tmall_page(keep_open=True) as page:

        def on_req(request):
            try:
                url = request.url or ""
                if "submit.htm" not in url and "draftSubmit" not in url:
                    return
                if request.method != "POST":
                    return
                post = request.post_data or ""
                parsed = parse_qs(post) if post else {}
                jb = (parsed.get("jsonBody") or [""])[0]
                sample = {}
                try:
                    body = json.loads(jb) if jb else {}
                    sample = {
                        "title": body.get("title"),
                        "shopping_title": body.get("shopping_title"),
                        "price": body.get("price"),
                        "keyProp": body.get("keyProp"),
                    }
                except Exception:  # noqa: BLE001
                    pass
                captured.append(
                    {
                        "phase": "request",
                        "url": url[:300],
                        "path": urlparse(url).path,
                        "form_keys": sorted(parsed.keys()),
                        "bx-v": request.headers.get("bx-v"),
                        "jsonBody_sample": sample,
                        "jsonBody_len": len(jb),
                    }
                )
                print("REQ", urlparse(url).path, sample.get("title"), "bx", request.headers.get("bx-v"))
            except Exception:  # noqa: BLE001
                return

        def on_resp(response):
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
                models = (body or {}).get("models") if isinstance(body, dict) else {}
                entry = {
                    "phase": "response",
                    "status": response.status,
                    "path": urlparse(url).path,
                    "url": url[:300],
                    "globalMessage": (models or {}).get("globalMessage"),
                    "formError": (models or {}).get("formError"),
                    "preview": (text or "")[:1200],
                }
                captured.append(entry)
                print(
                    "RESP",
                    entry["path"],
                    entry.get("globalMessage"),
                    entry.get("formError"),
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_req)
        page.on("response", on_resp)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(2500)

            # 多形态写 title 到 models + 组件
            fill = page.evaluate(
                """(imgUrl) => {
                  const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
                  const models = eng.getModels();
                  const fv = models.formValues || {};
                  const img = {url: imgUrl, pix:'200x200', size:475, name:'probe200.png'};
                  const titleText = '探针草稿重试标题请删';
                  fv.price = 99;
                  fv.quantity = 1;
                  // tmTitle：同时写 string 与 shopping_title
                  fv.title = titleText;
                  fv.shopping_title = {title: titleText};
                  fv.keyProp = Object.assign({}, fv.keyProp||{}, {'p-20000':{value:129665155,text:'哇爱'}});
                  fv.bindProp = Object.assign({}, fv.bindProp||{}, {'p-1951808':{value:21959,text:'否'}});
                  fv.itemProp = Object.assign({}, fv.itemProp||{}, {
                    'p-576146739':{value:94378,text:'卫生巾'},
                    'p-576148035':[{value:3450335,text:'日用'}],
                  });
                  fv.images = [img];
                  fv.mainImagesGroup = {images:[img]};
                  eng.updateModels({formValues: fv, formError: {}});

                  const setVal = (name, value) => {
                    const c = eng.getComponent(name);
                    if (!c) return 'missing';
                    try {
                      c.setProps(Object.assign({}, c.getProps()||{}, {value}));
                      c.emit && c.emit('change', value);
                      return 'ok';
                    } catch (e) { return String(e); }
                  };
                  return {
                    titleComp: setVal('title', titleText),
                    shoppingComp: setVal('shopping_title', {title: titleText}),
                    priceComp: setVal('price', 99),
                    qtyComp: setVal('quantity', 1),
                    keyComp: setVal('keyProp', fv.keyProp),
                    bindComp: setVal('bindProp', fv.bindProp),
                    itemComp: setVal('itemProp', fv.itemProp),
                    imgComp: setVal('mainImagesGroup', {images:[img]}),
                    fvTitle: eng.getModels().formValues.title,
                    fvShopping: eng.getModels().formValues.shopping_title,
                  };
                }""",
                IMG,
            )
            result["fill"] = fill
            print("fill", fill)

            page.evaluate(
                """() => {
                  for (const hit of Array.from(document.querySelectorAll('button')).filter(
                    b => /保存草稿|草稿保存/.test(b.innerText || '')
                  )) {
                    hit.classList.remove('hidden');
                    hit.style.cssText = 'display:inline-block!important;visibility:visible!important;opacity:1!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                    hit.click();
                  }
                }"""
            )

            for _ in range(40):
                page.wait_for_timeout(400)
                if any(
                    c.get("phase") == "response"
                    and "submit.htm" in (c.get("url") or "")
                    for c in captured
                ):
                    # 再等一下可能的第二次
                    page.wait_for_timeout(1500)
                    break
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
