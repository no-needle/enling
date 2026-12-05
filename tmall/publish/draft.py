# -*- coding: utf-8 -*-
"""仓库草稿：纯 HTTP ``previewDraftSubmit`` + ``submit.htm?submitType=draft``。

设计取舍
--------
- 本轮验收只落**仓库草稿**（``shelfTime.type=2`` + ``submitType=draft``），
  **不**打正式 ``submit.htm``，**不**点页面、不走 DOM / 草稿按钮。
- 一律 ``requests.Session``（登录 Cookie）；百侠拦或字段校验失败时把响应
  结构化返回，由编排层 / 探活脚本继续对照接口，而不是回退 UI RPA。

相关知识点
----------
- 表单 body：``application/x-www-form-urlencoded``
- ``jsonBody`` = 整包 formValues JSON 字符串
- 成功看 ``models.globalMessage.type == success``（顶层常无 success）
"""

from __future__ import annotations

# json：jsonBody / 响应解析。
import json

# logging：提交通道与错误摘要。
import logging

# time：globalExtendInfo 无现成 trace 时用毫秒戳凑一个。
import time

# typing：结果结构。
from typing import Any

from ..client import TmallClient
from .form_build import dump_form_sample

__all__ = [
    "preview_draft",
    "submit_draft",
    "publish_to_warehouse_draft",
    "parse_draft_response",
    "build_draft_form",
]

logger = logging.getLogger(__name__)

PREVIEW_PATH = (
    "/tmall/partEdit/previewDraftSubmit.htm?partEditScene=previewDraft"
)
DRAFT_SUBMIT_PATH = "/tmall/submit.htm?submitType=draft"


def parse_draft_response(body: Any, *, http_status: int = 200) -> dict[str, Any]:
    """统一解析草稿/预检响应。"""
    if not isinstance(body, dict):
        text = str(body or "")
        return {
            "ok": False,
            "http_status": http_status,
            "error": "non_json",
            "preview": text[:500],
            "looks_like_baxia": "taobao-error" in text.lower()
            or "____json4fe____" in text
            or "detail-exception" in text.lower(),
        }
    # x5sec / 滑动验证挤爆：``{ret:["FAIL_SYS_USER_VALIDATE", ...], data:{url: ...punish}}``
    ret = body.get("ret")
    if isinstance(ret, list) and any("VALIDATE" in str(x) or "SM::" in str(x) for x in ret):
        return {
            "ok": False,
            "http_status": http_status,
            "error": "x5sec_punish",
            "looks_like_baxia": True,
            "ret": ret,
            "punish_url": (body.get("data") or {}).get("url")
            if isinstance(body.get("data"), dict)
            else None,
            "body_keys": sorted(body.keys())[:40],
            "raw": body,
        }
    models = body.get("models") if isinstance(body.get("models"), dict) else {}
    gm = models.get("globalMessage") if isinstance(models, dict) else None
    form_error = models.get("formError") if isinstance(models, dict) else None
    gm_type = gm.get("type") if isinstance(gm, dict) else None
    ok = gm_type == "success"
    item_id = None
    if isinstance(gm, dict):
        data = gm.get("data") if isinstance(gm.get("data"), dict) else {}
        item_id = data.get("itemId") or data.get("id") or body.get("itemId")
    # 有的成功包把 id 放顶层 / models 其它节点
    if item_id is None and isinstance(body.get("itemId"), (str, int)):
        item_id = body.get("itemId")
    return {
        "ok": ok,
        "http_status": http_status,
        "globalMessage": gm,
        "formError": form_error,
        "itemId": item_id,
        "body_keys": sorted(body.keys())[:40],
        "raw": body,
    }


def _build_global_extend(schema: dict[str, Any]) -> str:
    g = schema.get("global") or {}
    models = schema.get("models") or {}
    full = models.get("global") if isinstance(models, dict) else None
    if isinstance(full, dict) and full.get("gpfRenderTrace"):
        trace = full.get("gpfRenderTrace")
    else:
        trace = g.get("gpfRenderTrace") or f"py-{int(time.time() * 1000)}"
    item_id = g.get("id") or g.get("itemId") or ""
    payload = {
        "startTraceId": trace,
        "skuDecoupling": "true",
        "fromAIPublish": "true",
        "id": str(item_id),
        "noIcmp": "true",
    }
    return json.dumps(payload, ensure_ascii=False)


def build_draft_form(
    schema: dict[str, Any],
    form_values: dict[str, Any],
    *,
    include_global: bool = True,
    include_optional: bool = True,
) -> dict[str, str]:
    """对齐 ``window.Json.request.draftSubmit`` 的表单字段。"""
    g = schema.get("global") or {}
    cat_id = str(g.get("catId") or schema.get("cat_id") or "").strip()
    item_id = str(g.get("id") or g.get("itemId") or "").strip()
    fields: dict[str, str] = {
        "catId": cat_id,
        "itemId": item_id,
        "jsonBody": json.dumps(form_values, ensure_ascii=False),
        "globalExtendInfo": _build_global_extend(schema),
    }
    if include_optional:
        optional = {
            "tmSpuPublishType": g.get("tmSpuPublishType"),
            "k": g.get("k"),
            "submitUrlDataKey": g.get("scUrlDataComp"),
            "roleType": g.get("roleType"),
            "globalScmExtendInfo": g.get("scmExtendInfo"),
            "dbDraftId": g.get("dbDraftId"),
        }
        for key, val in optional.items():
            if val is None or val == "":
                continue
            if isinstance(val, (dict, list)):
                fields[key] = json.dumps(val, ensure_ascii=False)
            else:
                fields[key] = str(val)
    elif g.get("tmSpuPublishType") not in (None, ""):
        # 实抓最小集仍常见 tmSpuPublishType
        fields["tmSpuPublishType"] = str(g.get("tmSpuPublishType"))

    if include_global:
        models = schema.get("models") or {}
        global_full = models.get("global") if isinstance(models, dict) else None
        if isinstance(global_full, dict):
            fields["global"] = json.dumps(global_full, ensure_ascii=False)
    return fields


def _post_form(
    client: TmallClient,
    path: str,
    form: dict[str, str],
    *,
    referer: str,
) -> tuple[int, Any, str]:
    headers = {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "x-requested-with": "XMLHttpRequest",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Referer": referer,
        "Origin": f"https://{client.domain}",
        "bx-v": "2.5.37",
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
    }
    resp = client.post(path, data=form, headers=headers)
    text = resp.text or ""
    try:
        body: Any = resp.json()
    except Exception:  # noqa: BLE001
        body = text
    return resp.status_code, body, text


def preview_draft(
    client: TmallClient,
    schema: dict[str, Any],
    form_values: dict[str, Any],
    **_ignored: Any,
) -> dict[str, Any]:
    """草稿预检（纯 Session）；失败不阻断主提交。"""
    form = build_draft_form(schema, form_values, include_global=True)
    referer = schema.get("publish_url") or f"https://{client.domain}/tmall/publish.htm"
    status, body, text = _post_form(client, PREVIEW_PATH, form, referer=referer)
    parsed = parse_draft_response(body, http_status=status)
    parsed["channel"] = "session"
    parsed["path"] = PREVIEW_PATH
    if not parsed.get("ok"):
        logger.info(
            "preview_draft 未成功 formError=%s preview=%s",
            parsed.get("formError"),
            (text or "")[:180],
        )
    return parsed


def submit_draft(
    client: TmallClient,
    schema: dict[str, Any],
    form_values: dict[str, Any],
    **_ignored: Any,
) -> dict[str, Any]:
    """主草稿提交：纯 Session POST ``submit.htm?submitType=draft``。"""
    # 先最小字段集（对齐实抓），失败再带齐 optional + global。
    referer = schema.get("publish_url") or f"https://{client.domain}/tmall/publish.htm"
    logger.info("submit_draft form sample=%s", dump_form_sample(form_values))

    attempts = [
        ("session_min", False, False),
        ("session_full", True, True),
    ]
    parsed: dict[str, Any] = {"ok": False}
    text = ""
    channel = "session_min"
    for channel, include_global, include_optional in attempts:
        form = build_draft_form(
            schema,
            form_values,
            include_global=include_global,
            include_optional=include_optional,
        )
        status, body, text = _post_form(
            client, DRAFT_SUBMIT_PATH, form, referer=referer
        )
        parsed = parse_draft_response(body, http_status=status)
        parsed["channel"] = channel
        parsed["form_keys"] = sorted(form.keys())
        if parsed.get("ok"):
            break
        # 已拿到业务 JSON（非百侠 HTML）就不必再换包装刷屏；仍试 full 一次。
        if not parsed.get("looks_like_baxia") and channel == "session_full":
            break

    parsed["path"] = DRAFT_SUBMIT_PATH
    parsed["form_sample"] = dump_form_sample(form_values)
    if not parsed.get("ok"):
        parsed["error_preview"] = (text or "")[:500]
    return parsed


def publish_to_warehouse_draft(
    client: TmallClient,
    schema: dict[str, Any],
    form_values: dict[str, Any],
    *,
    do_preview: bool = True,
    **_ignored: Any,
) -> dict[str, Any]:
    """预检（可选）+ 纯接口提交仓库草稿。"""
    preview = None
    if do_preview:
        preview = preview_draft(client, schema, form_values)
    submitted = submit_draft(client, schema, form_values)
    ok = bool(submitted.get("ok"))
    return {
        "ok": ok,
        "status": "仓库草稿" if ok else "草稿失败",
        "preview": preview,
        "submit": submitted,
        "itemId": submitted.get("itemId"),
        "channel": submitted.get("channel"),
        "formError": submitted.get("formError"),
    }
