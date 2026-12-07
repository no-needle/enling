# -*- coding: utf-8 -*-
"""仓库草稿 / 正式上架：纯 HTTP ``previewDraftSubmit`` + ``submit.htm``。

设计取舍
--------
- 默认仓库草稿：``shelfTime.type=2`` + ``submitType=draft``。
- 正式上架：``shelfTime.type=0`` + ``POST /tmall/submit.htm``（无 draft query）。
- ``jsonBody`` 对齐实抓：``models.global ∪ formValues``（``merge_submit_json_body``）。
- 一律 ``requests.Session``；百侠 / x5sec 失败结构化返回，不回退 UI RPA。

相关知识点
----------
- 成功：``models.globalMessage.type == success``；``successUrl`` 含 primaryId
- 草稿 path：``/tmall/submit.htm?submitType=draft``（auctionStatus≈-5）
- 正式 path：``/tmall/submit.htm``（auctionStatus≈0）
"""

from __future__ import annotations

# json：jsonBody / 响应解析。
import json

# logging：提交通道与错误摘要。
import logging

# re：从 successUrl 抽 primaryId。
import re

# time：globalExtendInfo 无现成 trace 时用毫秒戳。
import time

# typing：结果结构。
from typing import Any

# urllib.parse：解析 successUrl query。
from urllib.parse import parse_qs, urlparse

from ..client import TmallClient
from .form_build import dump_form_sample, merge_submit_json_body

__all__ = [
    "preview_draft",
    "submit_draft",
    "submit_formal",
    "publish_to_warehouse_draft",
    "publish_formal",
    "parse_draft_response",
    "build_draft_form",
]

logger = logging.getLogger(__name__)

PREVIEW_PATH = (
    "/tmall/partEdit/previewDraftSubmit.htm?partEditScene=previewDraft"
)
DRAFT_SUBMIT_PATH = "/tmall/submit.htm?submitType=draft"
FORMAL_SUBMIT_PATH = "/tmall/submit.htm"

_PRIMARY_ID_RE = re.compile(r"primaryId=(\d+)")


def parse_draft_response(body: Any, *, http_status: int = 200) -> dict[str, Any]:
    """统一解析草稿/提交响应（草稿与正式成功形态共用）。"""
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
    ret = body.get("ret")
    if isinstance(ret, list) and any(
        "VALIDATE" in str(x) or "SM::" in str(x) for x in ret
    ):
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
    success_url = None
    if isinstance(gm, dict):
        success_url = gm.get("successUrl")
        data = gm.get("data") if isinstance(gm.get("data"), dict) else {}
        item_id = data.get("itemId") or data.get("id") or body.get("itemId")
        if item_id is None and success_url:
            item_id = _primary_id_from_success_url(str(success_url))
    if item_id is None and isinstance(body.get("itemId"), (str, int)):
        item_id = body.get("itemId")
    return {
        "ok": ok,
        "http_status": http_status,
        "globalMessage": gm,
        "formError": form_error,
        "itemId": item_id,
        "successUrl": success_url,
        "body_keys": sorted(body.keys())[:40],
        "raw": body,
    }


def _primary_id_from_success_url(url: str) -> str | None:
    match = _PRIMARY_ID_RE.search(url or "")
    if match:
        return match.group(1)
    try:
        qs = parse_qs(urlparse(url).query)
        vals = qs.get("primaryId") or []
        return str(vals[0]) if vals else None
    except Exception:  # noqa: BLE001
        return None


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
    include_global_field: bool = False,
    include_optional: bool = True,
    merge_global_into_json: bool = True,
) -> dict[str, str]:
    """组草稿/提交表单。

    ``merge_global_into_json``：对齐实抓成功包，jsonBody = global ∪ formValues。
    """
    g = schema.get("global") or {}
    cat_id = str(g.get("catId") or schema.get("cat_id") or "").strip()
    item_id = str(g.get("id") or g.get("itemId") or "").strip()
    json_obj = (
        merge_submit_json_body(schema, form_values)
        if merge_global_into_json
        else form_values
    )
    fields: dict[str, str] = {
        # 正式成功包也带这些 null 键；草稿一并带上更贴近前端。
        "isLightCombine": "null",
        "isSetsCombine": "null",
        "combineToNormal": "null",
        "tmSpuPublishType": "null",
        "isUnBondedGift": "null",
        "spu_qf_param": "null",
        "catId": cat_id,
        "itemId": item_id,
        "jsonBody": json.dumps(json_obj, ensure_ascii=False),
        "globalExtendInfo": _build_global_extend(schema),
    }
    if include_optional:
        optional = {
            "k": g.get("k"),
            "submitUrlDataKey": g.get("scUrlDataComp"),
            "roleType": g.get("roleType"),
            "globalScmExtendInfo": g.get("scmExtendInfo"),
            "dbDraftId": g.get("dbDraftId"),
        }
        # tmSpuPublishType：有值覆盖 "null"
        if g.get("tmSpuPublishType") not in (None, ""):
            fields["tmSpuPublishType"] = str(g.get("tmSpuPublishType"))
        for key, val in optional.items():
            if val is None or val == "":
                continue
            if isinstance(val, (dict, list)):
                fields[key] = json.dumps(val, ensure_ascii=False)
            else:
                fields[key] = str(val)

    if include_global_field:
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
    schema: dict[str, Any] | None = None,
) -> tuple[int, Any, str]:
    headers = {
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "x-requested-with": "XMLHttpRequest",
        "Accept": "application/json, text/plain, */*",
        "Referer": referer,
        "Origin": f"https://{client.domain}",
        "bx-v": "2.5.37",
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "cache-control": "no-cache",
        "pragma": "no-cache",
    }
    # 实抓正式提交带 x-gpf-renderid / x-xsrf-token
    models = (schema or {}).get("models") or {}
    full_g = models.get("global") if isinstance(models, dict) else {}
    if isinstance(full_g, dict) and full_g.get("gpfRenderTrace"):
        headers["x-gpf-renderid"] = str(full_g.get("gpfRenderTrace"))
        headers["x-gpf-type"] = "0"
    # CookieJar 多域同名时 .get 会抛 CookieConflictError，逐项取最后一个非空。
    xsrf = ""
    for cookie in client.session.cookies:
        if cookie.name == "XSRF-TOKEN" and cookie.value:
            xsrf = cookie.value
    if xsrf:
        headers["x-xsrf-token"] = xsrf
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
    form = build_draft_form(
        schema, form_values, include_global_field=True, merge_global_into_json=True
    )
    referer = schema.get("publish_url") or f"https://{client.domain}/tmall/publish.htm"
    status, body, text = _post_form(
        client, PREVIEW_PATH, form, referer=referer, schema=schema
    )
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


def _submit_with_attempts(
    client: TmallClient,
    schema: dict[str, Any],
    form_values: dict[str, Any],
    *,
    path: str,
    log_label: str,
) -> dict[str, Any]:
    """对齐成功包字段集后 POST；先无单独 global 字段，再带 global 重试。"""
    referer = schema.get("publish_url") or f"https://{client.domain}/tmall/publish.htm"
    logger.info("%s form sample=%s", log_label, dump_form_sample(form_values))

    attempts = [
        ("session_aligned", False, True),
        ("session_with_global_field", True, True),
    ]
    parsed: dict[str, Any] = {"ok": False}
    text = ""
    channel = "session_aligned"
    for channel, include_global_field, include_optional in attempts:
        form = build_draft_form(
            schema,
            form_values,
            include_global_field=include_global_field,
            include_optional=include_optional,
            merge_global_into_json=True,
        )
        status, body, text = _post_form(
            client, path, form, referer=referer, schema=schema
        )
        parsed = parse_draft_response(body, http_status=status)
        parsed["channel"] = channel
        parsed["form_keys"] = sorted(form.keys())
        if parsed.get("ok"):
            break
        if not parsed.get("looks_like_baxia") and channel == "session_with_global_field":
            break

    parsed["path"] = path
    parsed["form_sample"] = dump_form_sample(form_values)
    if not parsed.get("ok"):
        parsed["error_preview"] = (text or "")[:500]
    return parsed


def submit_draft(
    client: TmallClient,
    schema: dict[str, Any],
    form_values: dict[str, Any],
    **_ignored: Any,
) -> dict[str, Any]:
    """主草稿提交：纯 Session POST ``submit.htm?submitType=draft``。"""
    return _submit_with_attempts(
        client,
        schema,
        form_values,
        path=DRAFT_SUBMIT_PATH,
        log_label="submit_draft",
    )


def submit_formal(
    client: TmallClient,
    schema: dict[str, Any],
    form_values: dict[str, Any],
    **_ignored: Any,
) -> dict[str, Any]:
    """正式上架：纯 Session POST ``/tmall/submit.htm``（无 submitType=draft）。

    调用方须保证 formValues 里 ``shelfTime.type=0``（立即上架）。
    """
    return _submit_with_attempts(
        client,
        schema,
        form_values,
        path=FORMAL_SUBMIT_PATH,
        log_label="submit_formal",
    )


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


def publish_formal(
    client: TmallClient,
    schema: dict[str, Any],
    form_values: dict[str, Any],
    *,
    do_preview: bool = True,
    **_ignored: Any,
) -> dict[str, Any]:
    """预检（可选）+ 正式上架提交。"""
    preview = None
    if do_preview:
        preview = preview_draft(client, schema, form_values)
    submitted = submit_formal(client, schema, form_values)
    ok = bool(submitted.get("ok"))
    return {
        "ok": ok,
        "status": "已上架" if ok else "数据异常",
        "preview": preview,
        "submit": submitted,
        "itemId": submitted.get("itemId"),
        "channel": submitted.get("channel"),
        "formError": submitted.get("formError"),
    }
