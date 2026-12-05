# -*- coding: utf-8 -*-
"""临时：CDP 打开 publish.htm，刷新 Session，同源 POST keyProp，并试探 uploadImage。

知识点：
- 表单 schema 已内嵌在 publish.htm 的 window.Json，进页后不一定再拉整包 schema
- 异步字段用 POST /tmall/asyncOpt.htm?optType=…，body 为 form：catId/itemId/jsonBody/globalExtendInfo
- 主图上传入口在组件 uploadConfig.picUploadApi = /tmall/uploadImage
"""

from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from common.envload import load_envs  # noqa: E402
from tmall.browser.runtime import launch_tmall_page  # noqa: E402
from tmall.session.import_cookies import import_browser_session  # noqa: E402

CAT_ID = "121414004"
PUBLISH_URL = (
    "https://sell.publish.tmall.com/tmall/publish.htm"
    f"?catId={CAT_ID}&fromAICategory=true&fromAIPublish=true&newRouter=1"
)
OUT = ROOT / "logs" / "tmall_schema_upload_cdp.json"
# 1x1 PNG，仅探活上传接口返回结构，不用于正式上架
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def main() -> int:
    load_envs("tmall")
    result: dict = {
        "publish_url": PUBLISH_URL,
        "catId": CAT_ID,
    }

    with launch_tmall_page(keep_open=True) as page:
        page.goto(PUBLISH_URL, wait_until="load", timeout=60_000)
        page.wait_for_timeout(2500)
        result["final_url"] = page.url

        # 从页面抽出 itemId / trace，供后续 asyncOpt
        meta = page.evaluate(
            """() => {
              const j = window.Json || {};
              const g = (j.models && j.models.global) || {};
              const fv = (j.models && j.models.formValues) || {};
              const icmp = (((j.components||{})['fakeCredit']||{}).props||{}).icmp
                || {};
              let itemId = g.id || g.itemId || (fv.global && fv.global.id) || null;
              let trace = null;
              try {
                const v = icmp.global && icmp.global.value;
                trace = v && (v.gpfRenderTrace || v.startTraceId) || null;
              } catch (e) {}
              // 兜底：从 HTML 字符串里抠
              const html = document.documentElement.innerHTML;
              if (!itemId) {
                const m = html.match(/"id"\\s*:\\s*(\\d{8,})/);
                if (m) itemId = m[1];
              }
              if (!trace) {
                const m2 = html.match(/gpfRenderTrace"\\s*:\\s*"([^"]+)"/);
                if (m2) trace = m2[1];
              }
              const req = j.request || {};
              const uploadHints = [];
              const walk = (o, path) => {
                if (!o || typeof o !== 'object') return;
                if (o.picUploadApi || o.uploadAsync || o.mediaUploadUrl || o.uploadAsyncUrl) {
                  uploadHints.push({
                    path,
                    picUploadApi: o.picUploadApi || null,
                    uploadAsync: o.uploadAsync || null,
                    uploadAsyncUrl: o.uploadAsyncUrl || null,
                    mediaUploadUrl: o.mediaUploadUrl || null,
                  });
                }
                for (const k of Object.keys(o)) {
                  if (uploadHints.length > 40) break;
                  walk(o[k], path ? path + '.' + k : k);
                }
              };
              walk(j.components || {}, 'components');
              return {
                itemId: itemId && String(itemId),
                trace,
                requestActions: Object.fromEntries(
                  Object.entries(req).map(([k, v]) => [k, (v && v.action) || null])
                ),
                keyPropSample: ((j.models||{}).keyProp||{}).dataSource
                  ? ((j.models||{}).keyProp.dataSource||[]).slice(0,3).map(x => ({
                      name: x.name, label: x.label, uiType: x.uiType, required: x.required,
                      childrenUrl: (x.async && x.async.childrenUrl) || null,
                    }))
                  : [],
                itemPropCount: (((j.models||{}).itemProp||{}).dataSource||[]).length,
                bindPropCount: (((j.models||{}).bindProp||{}).dataSource||[]).length,
                fieldNames: Object.keys(((j.models||{}).__fields__)||{}).slice(0,80),
                uploadHints: uploadHints.slice(0, 25),
              };
            }"""
        )
        result["page_meta"] = meta
        item_id = (meta or {}).get("itemId") or ""
        trace = (meta or {}).get("trace") or ""
        print("itemId", item_id, "trace", (trace or "")[:40])

        # 同源 POST keyProp（浏览器 Cookie，避免 requests Session 过期）
        keyprop = page.evaluate(
            """async ({catId, itemId, trace}) => {
              const body = new URLSearchParams();
              body.set('catId', catId);
              body.set('itemId', itemId || '');
              body.set('jsonBody', '{}');
              body.set('globalExtendInfo', JSON.stringify({
                startTraceId: trace || '',
                skuDecoupling: 'true',
                fromAIPublish: 'true',
                id: itemId || '',
                noIcmp: 'true',
              }));
              const url = '/tmall/asyncOpt.htm?optType=keyProp';
              const resp = await fetch(url, {
                method: 'POST',
                headers: {
                  'content-type': 'application/x-www-form-urlencoded; charset=UTF-8',
                  'x-requested-with': 'XMLHttpRequest',
                },
                body: body.toString(),
                credentials: 'include',
              });
              const text = await resp.text();
              let json = null;
              try { json = JSON.parse(text); } catch (e) {}
              return {
                http_status: resp.status,
                success: json && json.success,
                sessionExpired: json && json.sessionExpired,
                top_keys: json ? Object.keys(json).slice(0, 20) : [],
                data_keys: json && json.data && typeof json.data === 'object'
                  ? Object.keys(json.data).slice(0, 40) : [],
                data_name: json && json.data && (json.data.name || json.data.uiType),
                preview: text.slice(0, 500),
              };
            }""",
            {"catId": CAT_ID, "itemId": item_id, "trace": trace},
        )
        result["keyProp_post"] = keyprop
        print(
            "keyProp",
            keyprop.get("http_status"),
            "ok=",
            keyprop.get("success"),
            "expired=",
            keyprop.get("sessionExpired"),
            "top=",
            keyprop.get("top_keys"),
            "data=",
            keyprop.get("data_name") or keyprop.get("data_keys"),
        )

        # 用 Playwright APIRequest（继承浏览器 Cookie）试 multipart，字段名各试一次
        attempts: list[dict] = []
        upload_url = "https://sell.publish.tmall.com/tmall/uploadImage"
        for field in ("file", "Filedata", "image", "pic"):
            try:
                resp = page.context.request.post(
                    upload_url,
                    multipart={
                        field: {
                            "name": "probe.png",
                            "mimeType": "image/png",
                            "buffer": PNG_1X1,
                        },
                        "type": "picture",
                        "picType": "image",
                        "catId": CAT_ID,
                    },
                    headers={"x-requested-with": "XMLHttpRequest"},
                    timeout=30_000,
                )
                text = resp.text()
                try:
                    body = resp.json()
                except Exception:  # noqa: BLE001
                    body = None
                entry = {
                    "field": field,
                    "http_status": resp.status,
                    "top_keys": sorted(body.keys())[:30] if isinstance(body, dict) else [],
                    "success": body.get("success") if isinstance(body, dict) else None,
                    "errorInfo": body.get("errorInfo") if isinstance(body, dict) else None,
                    "url": body.get("url") or body.get("picUrl") if isinstance(body, dict) else None,
                    "preview": (text or "")[:500],
                }
                attempts.append(entry)
                print(
                    "uploadImage",
                    field,
                    entry["http_status"],
                    "success=",
                    entry["success"],
                    "err=",
                    entry["errorInfo"],
                    "url=",
                    entry["url"],
                )
                # 真正吃到文件后一般不再报「不能为空」
                if entry["success"] in (1, True, "true") or (
                    entry["errorInfo"] and "不能为空" not in str(entry["errorInfo"])
                ):
                    break
            except Exception as exc:  # noqa: BLE001
                attempts.append({"field": field, "error": str(exc)})
                print("uploadImage", field, "error", exc)
        result["uploadImage_post"] = {"attempts": attempts}

        # 刷新本地 Session（sync API 在某些 runtime 会冲突，失败只记日志）
        try:
            path, payload = import_browser_session()
            result["session_path"] = str(path)
            result["cookie_n"] = len(payload.get("cookies") or [])
            print("session_refreshed", result["cookie_n"])
        except Exception as exc:  # noqa: BLE001
            result["session_refresh_error"] = str(exc)
            print("session_refresh_fail", exc)

        time.sleep(0.5)

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
