# -*- coding: utf-8 -*-
"""临时：CDP 取 formValues，用 Playwright APIRequest（绕过页内百侠 hook）软探草稿提交。

正式上架不点；只打 submit.htm?submitType=draft，拿字段与校验响应形态。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_draft_submit_probe.json"


def _safe_parse(text: str):
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return None


def _summarize_body(body) -> dict:
    if not isinstance(body, dict):
        return {"raw_type": type(body).__name__}
    err_fields = []

    def walk(obj, path: str = "") -> None:
        if not isinstance(obj, dict) or len(err_fields) > 40:
            return
        msg = obj.get("message") or obj.get("msg") or obj.get("errorMsg")
        if msg:
            err_fields.append(
                {
                    "path": path,
                    "message": msg,
                    "name": obj.get("name") or obj.get("field"),
                }
            )
        for k, v in obj.items():
            if isinstance(v, dict):
                walk(v, f"{path}.{k}" if path else k)
            elif isinstance(v, list):
                for i, item in enumerate(v[:8]):
                    if isinstance(item, dict):
                        walk(item, f"{path}.{k}[{i}]" if path else f"{k}[{i}]")

    walk(body)
    return {
        "top_keys": sorted(body.keys())[:40],
        "success": body.get("success"),
        "sessionExpired": body.get("sessionExpired"),
        "messages": body.get("messages")
        or body.get("message")
        or body.get("errorMsg")
        or body.get("infoMsg")
        or body.get("msg"),
        "models_keys": sorted((body.get("models") or {}).keys())[:30]
        if isinstance(body.get("models"), dict)
        else [],
        "icmp_keys": sorted((body.get("icmp") or {}).keys())[:20]
        if isinstance(body.get("icmp"), dict)
        else [],
        "error_fields_sample": err_fields[:25],
    }


def main() -> int:
    load_envs("tmall")
    result: dict = {"publish_url": PUBLISH_URL, "catId": CAT_ID}

    with launch_tmall_page(keep_open=True) as page:
        page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
        page.wait_for_timeout(2000)
        result["final_url"] = page.url

        packed = page.evaluate(
            """() => {
              const safeStringify = (obj) => {
                const seen = new WeakSet();
                return JSON.stringify(obj, (k, v) => {
                  if (typeof v === 'object' && v !== null) {
                    if (seen.has(v)) return undefined;
                    seen.add(v);
                  }
                  if (typeof v === 'function' || typeof v === 'undefined') return undefined;
                  return v;
                });
              };
              const j = window.Json || {};
              const g = (j.models && j.models.global) || {};
              const fv = (j.models && j.models.formValues) || {};
              const req = j.request || {};
              return {
                global: {
                  catId: g.catId,
                  id: g.id,
                  k: g.k,
                  roleType: g.roleType,
                  tmSpuPublishType: g.tmSpuPublishType,
                  dbDraftId: g.dbDraftId,
                  scUrlDataComp: g.scUrlDataComp,
                  scmExtendInfo: g.scmExtendInfo,
                  bizExtendInfo: g.bizExtendInfo,
                  isLightCombine: g.isLightCombine,
                  isSetsCombine: g.isSetsCombine,
                  combineToNormal: g.combineToNormal,
                  isUnBondedGift: g.isUnBondedGift,
                  spu_qf_param: g.spu_qf_param,
                },
                draftFields: (req.draftSubmit || {}).fields || null,
                submitFields: (req.submit || {}).fields || null,
                draftAction: (req.draftSubmit || {}).action,
                submitAction: (req.submit || {}).action,
                formValueKeys: Object.keys(fv),
                formValuesJson: safeStringify(fv),
              };
            }"""
        )
        result["page_meta"] = {
            k: packed.get(k)
            for k in (
                "global",
                "draftFields",
                "submitFields",
                "draftAction",
                "submitAction",
                "formValueKeys",
            )
        }
        g = packed.get("global") or {}
        fv_text = packed.get("formValuesJson") or "{}"
        print(
            "itemId",
            g.get("id"),
            "fv_bytes",
            len(fv_text),
            "draftAction",
            packed.get("draftAction"),
        )

        def post_draft(form: dict, label: str) -> dict:
            # 丢掉空值，对齐前端 put 行为
            clean = {k: v for k, v in form.items() if v is not None and v != ""}
            url = "https://sell.publish.tmall.com/tmall/submit.htm?submitType=draft"
            resp = page.context.request.post(
                url,
                data=clean,
                headers={
                    "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                    "x-requested-with": "XMLHttpRequest",
                    "referer": page.url,
                    "origin": "https://sell.publish.tmall.com",
                    "accept": "application/json, text/javascript, */*; q=0.01",
                },
                timeout=60_000,
            )
            text = resp.text()
            body = _safe_parse(text)
            summary = _summarize_body(body)
            out = {
                "label": label,
                "http_status": resp.status,
                "content_type": resp.headers.get("content-type"),
                "sent_form_keys": sorted(clean.keys()),
                "jsonBody_bytes": len(str(clean.get("jsonBody") or "")),
                "preview": (text or "")[:2000],
                **summary,
            }
            print(
                label,
                out["http_status"],
                "ok=",
                out.get("success"),
                "keys=",
                out.get("top_keys"),
                "msg=",
                str(out.get("messages"))[:180],
            )
            return out

        # 1) 完整 fields 模板 + 当前 formValues
        form_full = {
            "catId": g.get("catId"),
            "itemId": g.get("id"),
            "tmSpuPublishType": g.get("tmSpuPublishType"),
            "k": g.get("k"),
            "submitUrlDataKey": g.get("scUrlDataComp"),
            "roleType": g.get("roleType"),
            "globalScmExtendInfo": (
                json.dumps(g["scmExtendInfo"], ensure_ascii=False)
                if isinstance(g.get("scmExtendInfo"), (dict, list))
                else g.get("scmExtendInfo")
            ),
            "jsonBody": fv_text,
            "dbDraftId": g.get("dbDraftId"),
        }
        result["draft_submit"] = post_draft(form_full, "draft_with_formValues")

        # 2) 最小 body
        result["draft_submit_empty_jsonBody"] = post_draft(
            {
                "catId": g.get("catId"),
                "itemId": g.get("id"),
                "jsonBody": "{}",
            },
            "draft_empty_jsonBody",
        )

        # 3) 正式提交 URL 只做「极空」探活，避免误上架：jsonBody={} 应被校验拦住
        formal = {
            "catId": g.get("catId"),
            "itemId": g.get("id"),
            "jsonBody": "{}",
        }
        url = "https://sell.publish.tmall.com/tmall/submit.htm"
        resp = page.context.request.post(
            url,
            data={k: v for k, v in formal.items() if v is not None and v != ""},
            headers={
                "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
                "x-requested-with": "XMLHttpRequest",
                "referer": page.url,
                "origin": "https://sell.publish.tmall.com",
                "accept": "application/json, text/javascript, */*; q=0.01",
            },
            timeout=60_000,
        )
        text = resp.text()
        body = _safe_parse(text)
        result["submit_empty_probe"] = {
            "http_status": resp.status,
            "sent_form_keys": sorted(formal.keys()),
            "preview": (text or "")[:2000],
            **_summarize_body(body),
        }
        print(
            "submit_empty",
            result["submit_empty_probe"]["http_status"],
            "ok=",
            result["submit_empty_probe"].get("success"),
            "keys=",
            result["submit_empty_probe"].get("top_keys"),
        )

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
