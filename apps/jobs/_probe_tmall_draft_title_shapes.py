# -*- coding: utf-8 -*-
"""临时：对 submit.htm?submitType=draft 试多种 title 形态，确认服务端期望。"""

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
OUT = ROOT / "logs" / "tmall_draft_title_shapes.json"
IMG = (
    "https://img.alicdn.com/imgextra/i4/1860852603/"
    "O1CN01qEoPMq1V6E907va5Y_!!1860852603.png"
)


def main() -> int:
    load_envs("tmall")
    result: dict = {"publish_url": PUBLISH_URL}

    with launch_tmall_page(keep_open=True) as page:
        page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
        page.wait_for_timeout(2000)

        # 从页面取一份接近真实的 jsonBody 骨架
        base = page.evaluate(
            """(imgUrl) => {
              const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
              const models = eng.getModels();
              const fv = JSON.parse(JSON.stringify(models.formValues || {}));
              const g = models.global || {};
              const img = {url: imgUrl, pix: '200x200', size: 475, name: 'probe200.png'};
              fv.price = 99;
              fv.quantity = 1;
              fv.keyProp = Object.assign({}, fv.keyProp || {}, {
                'p-20000': {value: 129665155, text: '哇爱'},
              });
              fv.bindProp = Object.assign({}, fv.bindProp || {}, {
                'p-1951808': {value: 21959, text: '否'},
              });
              fv.itemProp = Object.assign({}, fv.itemProp || {}, {
                'p-576146739': {value: 94378, text: '卫生巾'},
                'p-576148035': [{value: 3450335, text: '日用'}],
              });
              fv.images = [img];
              fv.mainImagesGroup = {images: [img]};
              const icmp = (window.Json && window.Json.components
                && window.Json.components.fakeCredit
                && window.Json.components.fakeCredit.props
                && window.Json.components.fakeCredit.props.icmp
                && window.Json.components.fakeCredit.props.icmp.global) || null;
              return {
                itemId: g.id,
                catId: g.catId || 121414004,
                formValues: fv,
                globalExtendInfo: {
                  startTraceId: (g.gpfRenderTrace || ''),
                  skuDecoupling: 'true',
                  fromAIPublish: 'true',
                  id: String(g.id || ''),
                  noIcmp: 'true',
                },
                icmpGlobal: icmp,
              };
            }""",
            IMG,
        )

        # 修正 trace：从页面 global / icmp 再取一次
        base2 = page.evaluate(
            """() => {
              const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
              const g = eng.getModels().global || {};
              let trace = g.gpfRenderTrace || '';
              try {
                const v = window.__icmpFeJson__ || {};
              } catch (e) {}
              // 从最近一次预览同款：读 Json models global
              const jg = (window.Json && window.Json.models && window.Json.models.global) || {};
              if (!trace) trace = jg.gpfRenderTrace || '';
              return {
                id: g.id || jg.id,
                trace,
                keys: Object.keys(g).slice(0, 30),
              };
            }"""
        )
        result["base_meta"] = {
            "itemId": base.get("itemId") or base2.get("id"),
            "trace_info": base2,
        }

        shapes = [
            ("string", "探针草稿标题形态A请删"),
            ("object_title", {"title": "探针草稿标题形态B请删"}),
            ("object_value", {"value": "探针草稿标题形态C请删"}),
            ("object_empty_then_str_shopping", "PROBE_SHOPPING"),
        ]

        rows = []
        for name, title_val in shapes:
            row = page.evaluate(
                """async ({base, name, titleVal, itemId, trace}) => {
                  const fv = JSON.parse(JSON.stringify(base.formValues));
                  if (name === 'object_empty_then_str_shopping') {
                    fv.title = {};
                    fv.shopping_title = {title: '探针草稿标题形态D请删'};
                  } else {
                    fv.title = titleVal;
                    fv.shopping_title = Object.assign({}, fv.shopping_title || {}, {
                      title: typeof titleVal === 'string' ? titleVal : (titleVal.title || titleVal.value || ''),
                    });
                  }
                  const body = new URLSearchParams();
                  body.set('catId', String(base.catId || 121414004));
                  body.set('itemId', String(itemId || ''));
                  body.set('jsonBody', JSON.stringify(fv));
                  body.set('globalExtendInfo', JSON.stringify({
                    startTraceId: trace || '',
                    skuDecoupling: 'true',
                    fromAIPublish: 'true',
                    id: String(itemId || ''),
                    noIcmp: 'true',
                  }));
                  // 用 XHR，部分环境比 fetch 少被百侠拦
                  const text = await new Promise((resolve, reject) => {
                    const xhr = new XMLHttpRequest();
                    xhr.open('POST', '/tmall/submit.htm?submitType=draft', true);
                    xhr.setRequestHeader('content-type', 'application/x-www-form-urlencoded; charset=UTF-8');
                    xhr.setRequestHeader('x-requested-with', 'XMLHttpRequest');
                    xhr.withCredentials = true;
                    xhr.onload = () => resolve(xhr.responseText || '');
                    xhr.onerror = () => reject(new Error('xhr_error'));
                    xhr.send(body.toString());
                  });
                  let json = null;
                  try { json = JSON.parse(text); } catch (e) {}
                  const models = (json && json.models) || {};
                  const gm = models.globalMessage || {};
                  const fe = models.formError || {};
                  return {
                    name,
                    titleType: typeof titleVal,
                    is_html: /^\\s*</.test(text),
                    top_keys: json ? Object.keys(json) : [],
                    globalMessage: gm,
                    formErrorKeys: Object.keys(fe),
                    formErrorTitle: fe.title || null,
                    preview: text.slice(0, 800),
                  };
                }""",
                {
                    "base": base,
                    "name": name,
                    "titleVal": title_val,
                    "itemId": result["base_meta"]["itemId"],
                    "trace": (base2 or {}).get("trace") or "",
                },
            )
            rows.append(row)
            print(
                name,
                "html=",
                row.get("is_html"),
                "gm=",
                row.get("globalMessage"),
                "feTitle=",
                row.get("formErrorTitle"),
            )

        # 同步试 draftSubmit.htm 缺参补 global
        draft_submit = page.evaluate(
            """async ({base, itemId, trace}) => {
              const fv = JSON.parse(JSON.stringify(base.formValues));
              fv.title = '探针草稿draftSubmit请删';
              fv.shopping_title = {title: fv.title};
              const body = new URLSearchParams();
              body.set('catId', String(base.catId || 121414004));
              body.set('itemId', String(itemId || ''));
              body.set('jsonBody', JSON.stringify(fv));
              body.set('globalExtendInfo', JSON.stringify({
                startTraceId: trace || '',
                skuDecoupling: 'true',
                fromAIPublish: 'true',
                id: String(itemId || ''),
                noIcmp: 'true',
              }));
              if (base.icmpGlobal) body.set('global', JSON.stringify(base.icmpGlobal));
              const text = await new Promise((resolve, reject) => {
                const xhr = new XMLHttpRequest();
                xhr.open('POST', '/tmall/draftSubmit.htm', true);
                xhr.setRequestHeader('content-type', 'application/x-www-form-urlencoded; charset=UTF-8');
                xhr.setRequestHeader('x-requested-with', 'XMLHttpRequest');
                xhr.withCredentials = true;
                xhr.onload = () => resolve(xhr.responseText || '');
                xhr.onerror = () => reject(new Error('xhr_error'));
                xhr.send(body.toString());
              });
              let json = null;
              try { json = JSON.parse(text); } catch (e) {}
              return {
                is_html: /^\\s*</.test(text),
                models_keys: json && json.models ? Object.keys(json.models) : [],
                globalMessage: json && json.models && json.models.globalMessage,
                formError: json && json.models && json.models.formError,
                preview: text.slice(0, 800),
              };
            }""",
            {
                "base": base,
                "itemId": result["base_meta"]["itemId"],
                "trace": (base2 or {}).get("trace") or "",
            },
        )
        rows.append({"name": "draftSubmit.htm+global", **draft_submit})
        print("draftSubmit", draft_submit.get("globalMessage"), draft_submit.get("formError"))

        result["rows"] = rows

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
