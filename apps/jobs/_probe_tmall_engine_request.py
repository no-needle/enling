# -*- coding: utf-8 -*-
"""探索：发布页 engine 是否暴露 draftSubmit 协议调用（不点按钮、不填输入框）。

流程：Session 组好 formValues → 打开发布页 → updateModels → 调 engine 请求层。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402

CAT_ID = "121414004"
OUT = ROOT / "logs" / "tmall_engine_request.json"
TITLE = "哇爱刀纸产妇专用一次性加宽大卷亲肤干爽待产包产后产房护理安心"


def main() -> int:
    load_envs("tmall")
    from tmall.browser.runtime import launch_tmall_page
    from tmall.client import TmallClient
    from tmall.publish.form_build import build_form_values, dump_form_sample
    from tmall.publish.schema import fetch_publish_schema
    from tmall.publish.upload import upload_main_image

    client = TmallClient()
    client.load_session()
    schema = fetch_publish_schema(client, CAT_ID)
    imgs = list((ROOT / "logs" / "tmall_publish_media").glob("*.jpg"))
    image = upload_main_image(
        client, imgs[0], referer=schema.get("publish_url") or ""
    )
    mapped = {
        "title": TITLE,
        "shopping_title": TITLE,
        "brand": "哇爱",
        "freight_name": "",
        "attrs": {
            "是否有护翼": {"value": 21959, "text": "否"},
            "产品类型": {"value": 6174474, "text": "产妇卫生巾"},
            "适用场景": [{"value": 19544012, "text": "产后护理"}],
        },
        "skus": [{"price": 99, "quantity": 1, "outer_id": ""}],
    }
    fv = build_form_values(schema, mapped, image=image)
    result = {"sample": dump_form_sample(fv), "rows": []}

    with launch_tmall_page() as page:
        page.goto(schema["publish_url"], wait_until="load", timeout=60_000)
        page.wait_for_timeout(2500)

        info = page.evaluate(
            """(fv) => {
              const eng = (window.__SELL_STATE__ && window.__SELL_STATE__.engine)
                || (window.GlobalStore && window.GlobalStore.engine);
              if (!eng) return {error: 'no engine'};
              const keys = Object.keys(eng).slice(0, 80);
              const proto = Object.getOwnPropertyNames(Object.getPrototypeOf(eng) || {}).slice(0, 80);
              eng.updateModels({formValues: fv, formError: {}});
              const after = (eng.getModels().formValues || {}).title;
              // 搜可能的请求入口
              const cand = [];
              for (const k of [...keys, ...proto]) {
                if (/request|submit|draft|dispatch|emit|trigger|invoke/i.test(k)) cand.push(k);
              }
              let reqCfg = null;
              try { reqCfg = window.Json && window.Json.request && window.Json.request.draftSubmit; } catch (e) {}
              return {keys, proto, cand, titleAfter: after, reqCfg};
            }""",
            fv,
        )
        result["engine_info"] = info
        print("engine cand", info.get("cand"), "title", info.get("titleAfter"), flush=True)

        # 尝试几种常见调用
        trials = page.evaluate(
            """async () => {
              const eng = (window.__SELL_STATE__ && window.__SELL_STATE__.engine)
                || (window.GlobalStore && window.GlobalStore.engine);
              const out = [];
              const tryCall = async (name, fn) => {
                try {
                  const r = await fn();
                  out.push({name, ok: true, result: r && (typeof r === 'object' ? JSON.parse(JSON.stringify(r)) : String(r))});
                } catch (e) {
                  out.push({name, ok: false, error: String(e && e.message || e)});
                }
              };
              // 1) emit draft-btn click 事件到总线（非 DOM click）
              await tryCall('emit_draft-btn', () => {
                if (eng.emit) return eng.emit('draft-btn:click');
                if (eng.trigger) return eng.trigger('draft-btn:click');
                throw new Error('no emit');
              });
              await tryCall('emit_draftSubmit', () => {
                if (eng.emit) return eng.emit('draftSubmit');
                throw new Error('no emit');
              });
              // 2) request 配置驱动
              await tryCall('request_draftSubmit', () => {
                if (typeof eng.request === 'function') return eng.request('draftSubmit');
                if (eng.requests && typeof eng.requests.draftSubmit === 'function') {
                  return eng.requests.draftSubmit();
                }
                throw new Error('no request api');
              });
              // 3) GlobalStore action
              await tryCall('GlobalStore_dispatch', () => {
                const gs = window.GlobalStore;
                if (gs && typeof gs.dispatch === 'function') {
                  return gs.dispatch({type: 'draftSubmit'});
                }
                throw new Error('no dispatch');
              });
              return out;
            }"""
        )
        result["trials"] = trials
        print("trials", json.dumps(trials, ensure_ascii=False)[:800], flush=True)
        page.wait_for_timeout(3000)

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
