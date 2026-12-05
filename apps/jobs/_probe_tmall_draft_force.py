# -*- coding: utf-8 -*-
"""临时：强制点「草稿保存」，监听 submit.htm；填写最少前端可见值以提高发请求概率。"""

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
OUT = ROOT / "logs" / "tmall_draft_force_probe.json"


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
                form_keys = []
                form_scalar = {}
                json_len = 0
                try:
                    parsed = parse_qs(post)
                    form_keys = sorted(parsed.keys())
                    for k, vs in parsed.items():
                        if k == "jsonBody":
                            json_len = len(vs[0]) if vs else 0
                        elif vs:
                            form_scalar[k] = vs[0][:100]
                except Exception:  # noqa: BLE001
                    pass
                captured.append(
                    {
                        "phase": "request",
                        "method": request.method,
                        "url": url[:500],
                        "form_keys": form_keys,
                        "form_scalar": form_scalar,
                        "jsonBody_len": json_len,
                        "post_len": len(post),
                        "bx-v": request.headers.get("bx-v"),
                        "f-refer": request.headers.get("f-refer"),
                        "content-type": request.headers.get("content-type"),
                    }
                )
                print("REQ", form_keys, "json_len", json_len, "bx", request.headers.get("bx-v"))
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
                entry = {
                    "phase": "response",
                    "status": response.status,
                    "url": url[:500],
                    "mime": (response.headers or {}).get("content-type"),
                    "location": (response.headers or {}).get("location"),
                    "top_keys": sorted(body.keys())[:40] if isinstance(body, dict) else [],
                    "success": body.get("success") if isinstance(body, dict) else None,
                    "is_html": bool(text and text.lstrip().startswith("<")),
                    "preview": (text or "")[:2000],
                }
                captured.append(entry)
                print(
                    "RESP",
                    entry["status"],
                    entry["top_keys"],
                    "html=",
                    entry["is_html"],
                    "loc=",
                    entry["location"],
                )
            except Exception:  # noqa: BLE001
                return

        page.on("request", on_request)
        page.on("response", on_response)

        try:
            page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
            page.wait_for_timeout(2500)
            result["final_url"] = page.url

            # 写入最少可感知字段到 models.formValues（不一定驱动受控组件，但供 submit 模板读取）
            primed = page.evaluate(
                """() => {
                  const j = window.Json || {};
                  const fv = (j.models && j.models.formValues) || {};
                  const g = (j.models && j.models.global) || {};
                  // 品牌
                  fv.keyProp = fv.keyProp || {};
                  fv.keyProp['p-20000'] = {value: 129665155, text: '哇爱'};
                  fv.title = '探针草稿勿上架' + Date.now().toString().slice(-6);
                  fv.shopping_title = fv.shopping_title || {};
                  fv.shopping_title.title = fv.title;
                  // 主图：用已探活的 CDN 图
                  const img = {
                    url: 'https://img.alicdn.com/imgextra/i4/1860852603/O1CN01qEoPMq1V6E907va5Y_!!1860852603.png',
                  };
                  fv.mainImagesGroup = fv.mainImagesGroup || {};
                  fv.images = [img];
                  fv.mainImagesGroup.images = [img];
                  fv.guideImageGroup = fv.guideImageGroup || {};
                  fv.guideImageGroup.whiteBgImage = [img];
                  return {
                    title: fv.title,
                    itemId: g.id,
                    keyProp: fv.keyProp,
                    images_n: (fv.images || []).length,
                  };
                }"""
            )
            result["primed"] = primed
            print("primed", primed)

            # 强制点草稿保存（可能有两个按钮）
            click = page.evaluate(
                """() => {
                  const buttons = Array.from(document.querySelectorAll('button'));
                  const hits = buttons.filter(b => /保存草稿|草稿保存/.test((b.innerText || '').trim()));
                  const out = [];
                  for (const hit of hits) {
                    hit.classList.remove('hidden');
                    hit.style.cssText = 'display:inline-block!important;visibility:visible!important;opacity:1!important';
                    hit.removeAttribute('disabled');
                    try { hit.click(); out.push({text:(hit.innerText||'').trim(), cls:hit.className}); }
                    catch (e) { out.push({error:String(e)}); }
                  }
                  return out;
                }"""
            )
            result["force_click"] = click
            print("force_click", click)

            # 等 loading / 请求
            for i in range(25):
                page.wait_for_timeout(400)
                if any(c.get("phase") == "response" for c in captured):
                    break
                # 采集可能的校验 toast
                if i in (5, 12, 20):
                    toast = page.evaluate(
                        """() => {
                          const nodes = Array.from(document.querySelectorAll(
                            '.next-message, .next-balloon, .sell-message, [class*=\"toast\"], [class*=\"Message\"]'
                          ));
                          return nodes.map(n => (n.innerText||'').trim().slice(0,120)).filter(Boolean).slice(0,10);
                        }"""
                    )
                    result.setdefault("toasts", []).append({"i": i, "toast": toast})
                    if toast:
                        print("toast", toast)

            # 再试一次：直接调用可能暴露的 submit action（读取 request 配置打印）
            result["request_draft_cfg"] = page.evaluate(
                """() => {
                  const r = (window.Json && window.Json.request && window.Json.request.draftSubmit) || null;
                  return r;
                }"""
            )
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
