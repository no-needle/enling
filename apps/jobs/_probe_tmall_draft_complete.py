# -*- coding: utf-8 -*-
"""临时：补齐草稿前端必填，抓 previewDraftSubmit / submit.htm 完整请求响应。

必填来自上次 formError：
- mainImagesGroup（1:1主图）
- keyProp.p-20000 品牌
- bindProp.p-1951808 是否有护翼
- itemProp.p-576146739 产品类型 / p-576148035 适用场景
"""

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
OUT = ROOT / "logs" / "tmall_draft_complete_probe.json"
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
                if request.method != "POST":
                    return
                keep = (
                    "submit.htm" in url
                    or "previewDraft" in url
                    or "draftSubmit" in url
                    or "/sell/batch/image/" in url
                )
                if not keep:
                    return
                post = request.post_data or ""
                parsed = parse_qs(post) if post else {}
                entry = {
                    "phase": "request",
                    "path": urlparse(url).path,
                    "url": url[:400],
                    "form_keys": sorted(parsed.keys()),
                    "bx-v": request.headers.get("bx-v"),
                    "f-refer": request.headers.get("f-refer"),
                    "content-type": request.headers.get("content-type"),
                    "post_len": len(post),
                    "form_scalar": {
                        k: (v[0][:200] if v else "")
                        for k, v in parsed.items()
                        if k != "jsonBody"
                    },
                    "jsonBody_len": len((parsed.get("jsonBody") or [""])[0]),
                    "jsonBody_keys": [],
                    "post_preview": post[:2500],
                }
                jb = (parsed.get("jsonBody") or [""])[0]
                if jb:
                    try:
                        body = json.loads(jb)
                        if isinstance(body, dict):
                            entry["jsonBody_keys"] = sorted(body.keys())[:60]
                            # 抽样关键字段
                            entry["jsonBody_sample"] = {
                                "title": body.get("title"),
                                "price": body.get("price"),
                                "quantity": body.get("quantity"),
                                "keyProp": body.get("keyProp"),
                                "images_n": len(body.get("images") or [])
                                if isinstance(body.get("images"), list)
                                else None,
                                "mainImagesGroup": body.get("mainImagesGroup"),
                            }
                    except Exception:  # noqa: BLE001
                        pass
                captured.append(entry)
                print(
                    "REQ",
                    entry["path"],
                    entry["form_keys"],
                    "bx=",
                    entry["bx-v"],
                    "jb_keys=",
                    entry["jsonBody_keys"][:12],
                )
            except Exception:  # noqa: BLE001
                return

        def on_resp(response):
            try:
                url = response.url or ""
                if not (
                    "submit.htm" in url
                    or "previewDraft" in url
                    or "draftSubmit" in url
                ):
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
                entry = {
                    "phase": "response",
                    "status": response.status,
                    "path": urlparse(url).path,
                    "url": url[:400],
                    "mime": (response.headers or {}).get("content-type"),
                    "top_keys": sorted(body.keys())[:50] if isinstance(body, dict) else [],
                    "success": body.get("success") if isinstance(body, dict) else None,
                    "is_html": bool(text and text.lstrip().startswith("<")),
                    "preview": (text or "")[:3500],
                }
                if isinstance(body, dict):
                    for k in ("messages", "message", "errorMsg", "msg", "infoMsg", "models"):
                        if k in body:
                            entry[k] = body[k] if k != "models" else sorted(
                                (body[k] or {}).keys()
                            )[:30]
                captured.append(entry)
                print(
                    "RESP",
                    entry["path"],
                    entry["status"],
                    "ok=",
                    entry["success"],
                    "keys=",
                    entry["top_keys"][:15],
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_req)
        page.on("response", on_resp)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(2500)

            filled = page.evaluate(
                """(imgUrl) => {
                  const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
                  const models = eng.getModels();
                  const fv = models.formValues || {};
                  const img = {
                    url: imgUrl,
                    pix: '200x200',
                    size: 475,
                    name: 'probe200.png',
                  };

                  // ---- formValues 主数据 ----
                  fv.price = 99;
                  fv.quantity = 1;
                  fv.title = '探针草稿勿上架请删';
                  fv.shopping_title = Object.assign({}, fv.shopping_title || {}, {title: fv.title});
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

                  eng.updateModels({
                    formValues: fv,
                    keyProp: Object.assign({}, models.keyProp || {}, {
                      // 有的实现把选中值放在独立 model；保留 dataSource 不动
                    }),
                    formError: {},
                  });

                  const setCompValue = (name, value) => {
                    const c = eng.getComponent(name);
                    if (!c) return {name, ok: false, reason: 'missing'};
                    try {
                      const p = c.getProps() || {};
                      c.setProps(Object.assign({}, p, {value}));
                      if (c.emit) {
                        try { c.emit('change', value); } catch (e) {}
                        try { c.emit('onChange', value); } catch (e) {}
                      }
                      return {name, ok: true, data: c.getData && c.getData()};
                    } catch (e) {
                      return {name, ok: false, error: String(e)};
                    }
                  };

                  const compResults = [
                    setCompValue('price', 99),
                    setCompValue('quantity', 1),
                    setCompValue('title', fv.title),
                    setCompValue('keyProp', fv.keyProp),
                    setCompValue('bindProp', fv.bindProp),
                    setCompValue('itemProp', fv.itemProp),
                    setCompValue('mainImagesGroup', {images: [img]}),
                    setCompValue('images', [img]),
                  ];

                  const after = eng.getModels().formValues || {};
                  return {
                    price: after.price,
                    quantity: after.quantity,
                    title: after.title,
                    keyProp: after.keyProp,
                    bindProp: after.bindProp,
                    itemProp: {
                      'p-576146739': after.itemProp && after.itemProp['p-576146739'],
                      'p-576148035': after.itemProp && after.itemProp['p-576148035'],
                    },
                    mainImagesGroup: after.mainImagesGroup,
                    images_n: (after.images || []).length,
                    compResults: compResults.map(r => ({
                      name: r.name,
                      ok: r.ok,
                      reason: r.reason,
                      error: r.error,
                    })),
                  };
                }""",
                IMG,
            )
            result["filled"] = filled
            print("filled", json.dumps(filled, ensure_ascii=False)[:800])

            # 点草稿
            page.evaluate(
                """() => {
                  for (const hit of Array.from(document.querySelectorAll('button')).filter(
                    b => /保存草稿|草稿保存/.test(b.innerText || '')
                  )) {
                    hit.classList.remove('hidden');
                    hit.style.cssText =
                      'display:inline-block!important;visibility:visible!important;opacity:1!important;position:fixed;left:20px;bottom:80px;z-index:99999';
                    hit.removeAttribute('disabled');
                    hit.click();
                  }
                }"""
            )

            snapshots = []
            for i in range(40):
                page.wait_for_timeout(400)
                if any(
                    c.get("phase") == "response" and "submit.htm" in (c.get("path") or "")
                    for c in captured
                ):
                    break
                if i in (4, 10, 18, 28):
                    err = page.evaluate(
                        """() => {
                          const eng = window.__SELL_STATE__.engine || window.GlobalStore.engine;
                          const fe = (eng.getModels() || {}).formError || {};
                          const msgs = [];
                          const walk = (o, p) => {
                            if (!o || typeof o !== 'object') return;
                            if (Array.isArray(o.message) && o.message.length) {
                              msgs.push({path: p, message: o.message});
                            } else if (o.message && typeof o.message === 'string') {
                              msgs.push({path: p, message: o.message});
                            }
                            for (const [k, v] of Object.entries(o)) {
                              if (v && typeof v === 'object') walk(v, p ? p + '.' + k : k);
                            }
                          };
                          walk(fe, '');
                          return {
                            formErrorMsgs: msgs.slice(0, 30),
                            fv_price: (eng.getModels().formValues || {}).price,
                            fv_keyProp: (eng.getModels().formValues || {}).keyProp,
                            fv_images: (eng.getModels().formValues || {}).images,
                            fv_main: (eng.getModels().formValues || {}).mainImagesGroup,
                          };
                        }"""
                    )
                    snapshots.append({"i": i, **err})
                    print(
                        "snap",
                        i,
                        "errs",
                        len(err.get("formErrorMsgs") or []),
                        json.dumps(err.get("formErrorMsgs"), ensure_ascii=False)[:400],
                    )
            result["snapshots"] = snapshots

            # 若仍无 submit.htm，直接用页内 XHR 打 previewDraft（已观察到可过百侠）
            if not any("previewDraft" in (c.get("path") or "") for c in captured):
                print("no preview captured yet; waiting more")
                page.wait_for_timeout(2000)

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
