# -*- coding: utf-8 -*-
"""临时：DOM 填标题后再点草稿，观察是否仍 CHK_BASIC_REQUIRED。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_title_dom_draft.json"
TITLE = "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"


def main() -> int:
    load_envs("tmall")
    captured = []
    result = {"title": TITLE}

    with launch_tmall_page(keep_open=True) as page:

        def on_resp(response):
            url = response.url or ""
            if "submit.htm" not in url:
                return
            try:
                body = response.json()
            except Exception:
                body = (response.text() or "")[:500]
            models = body.get("models") if isinstance(body, dict) else {}
            captured.append(
                {
                    "url": url[:200],
                    "status": response.status,
                    "gm": (models or {}).get("globalMessage"),
                    "fe": (models or {}).get("formError"),
                }
            )
            print("RESP", captured[-1])

        page.on("response", on_resp)
        page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
        page.wait_for_timeout(2500)

        # 用 Playwright fill 打标题输入
        filled = page.evaluate(
            """(title) => {
              const inputs = Array.from(document.querySelectorAll('input, textarea'));
              const hits = [];
              for (const el of inputs) {
                const box = el.closest('[class*=title], .next-form-item, label, div') || el.parentElement;
                const text = ((box && box.innerText) || '').slice(0, 80);
                if (!/商品标题|宝贝标题/.test(text) && !(el.placeholder || '').includes('标题')) continue;
                el.focus();
                const proto = el.tagName === 'TEXTAREA'
                  ? window.HTMLTextAreaElement.prototype
                  : window.HTMLInputElement.prototype;
                const desc = Object.getOwnPropertyDescriptor(proto, 'value');
                if (desc && desc.set) desc.set.call(el, title);
                else el.value = title;
                el.dispatchEvent(new Event('input', {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
                hits.push({tag: el.tagName, value: el.value, near: text.slice(0, 40)});
              }
              const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
              eng.updateModels({
                formValues: Object.assign({}, eng.getModels().formValues || {}, {
                  title,
                  shopping_title: {title},
                  price: 99,
                  quantity: 1,
                  shelfTime: Object.assign({}, (eng.getModels().formValues||{}).shelfTime||{}, {type:2}),
                }),
                formError: {},
              });
              const c = eng.getComponent('title');
              if (c && c.setProps) {
                c.setProps(Object.assign({}, c.getProps()||{}, {value: title}));
                if (c.emit) c.emit('change', title);
              }
              return {
                hits,
                engineTitle: (eng.getModels().formValues || {}).title,
              };
            }""",
            TITLE,
        )
        result["filled"] = filled
        print("filled", filled)

        # 也试 locator
        try:
            loc = page.get_by_placeholder("标题")
            if loc.count() == 0:
                loc = page.locator("input").filter(has=page.locator("xpath=..")).first
            # 更稳：按 label
            page.get_by_text("商品标题", exact=False).first.click(timeout=2000)
        except Exception as exc:
            print("label_click_warn", exc)

        page.evaluate(
            """() => {
              const buttons = Array.from(document.querySelectorAll('button'));
              for (const hit of buttons.filter(b => /保存草稿|草稿保存/.test(b.innerText||''))) {
                hit.style.cssText='display:inline-block!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                hit.removeAttribute('disabled');
                hit.click();
              }
            }"""
        )
        for _ in range(30):
            page.wait_for_timeout(400)
            if captured:
                page.wait_for_timeout(800)
                break
        result["captured"] = captured

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
