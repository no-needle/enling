# -*- coding: utf-8 -*-
"""拉取 ``publish.htm`` 并解析 ``window.Json`` 表单 schema。

设计取舍
--------
- 天猫发布**没有**独立 schema XHR；整包 SSR 进 HTML（见 PUBLISH_PROBE）。
- 解析出 ``__fields__``、``formValues`` 初值、``global``、``request.*``、
  各属性 ``dataSource``，供 ``form_build`` / ``draft`` 使用。
- 用正则截取 ``window.Json = {...};`` 再 ``json.loads``；失败时再试
  ``JSON.parse`` 风格宽松修复（去尾逗号等）——宁可明确报错也不静默空 schema。

相关知识点
----------
- ``models.keyProp`` / ``bindProp`` / ``itemProp``：属性控件 + dataSource
- ``request.draftSubmit.fields``：草稿 POST 表单字段清单
- ``global.id``：进页即有的草稿/占位 itemId，提交要原样带回
"""

from __future__ import annotations

# json：解析 window.Json。
import json

# re：从 HTML 截取 Json 赋值。
import re

# typing：结构标注。
from typing import Any

# urllib.parse：拼 publish.htm query。
from urllib.parse import urlencode

from ..client import TmallClient
from .category_page import PublishError

__all__ = [
    "PUBLISH_PATH",
    "fetch_publish_schema",
    "extract_window_json",
    "summarize_schema",
]

PUBLISH_PATH = "/tmall/publish.htm"

# window.Json = {...};  — 值可能极大，用非贪婪到 ``;\s*\n`` / ``;</script>``。
_WINDOW_JSON_RE = re.compile(
    r"window\.Json\s*=\s*(\{.*?\})\s*;\s*(?:\n|</script>|$)",
    re.DOTALL,
)


def extract_window_json(html: str) -> dict[str, Any]:
    """从 publish.htm HTML 抽出 ``window.Json`` 对象。"""
    text = html or ""
    match = _WINDOW_JSON_RE.search(text)
    if not match:
        # 兜底：有的构建写成 window["Json"]=
        alt = re.search(
            r'window\["Json"\]\s*=\s*(\{.*?\})\s*;',
            text,
            re.DOTALL,
        )
        if not alt:
            raise PublishError("publish.htm 未找到 window.Json")
        raw = alt.group(1)
    else:
        raw = match.group(1)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PublishError(f"window.Json 解析失败：{exc}") from None
    if not isinstance(data, dict):
        raise PublishError("window.Json 不是对象")
    return data


def summarize_schema(window_json: dict[str, Any]) -> dict[str, Any]:
    """抽出编排常用摘要，避免把几十万字符整包往上抛。"""
    models = window_json.get("models") or {}
    if not isinstance(models, dict):
        models = {}
    global_model = models.get("global") or window_json.get("global") or {}
    if not isinstance(global_model, dict):
        global_model = {}
    form_values = models.get("formValues") or {}
    if not isinstance(form_values, dict):
        form_values = {}
    fields = models.get("__fields__") or []
    request = window_json.get("request") or {}
    if not isinstance(request, dict):
        request = {}

    def _prop_labels(block_name: str) -> list[dict[str, Any]]:
        block = models.get(block_name) or {}
        if not isinstance(block, dict):
            return []
        # 常见：models.keyProp 本身是 {dataSource:[...]} 或嵌在 props
        source = block.get("dataSource")
        if not isinstance(source, list):
            props = block.get("props") if isinstance(block.get("props"), dict) else {}
            source = props.get("dataSource") if isinstance(props, dict) else None
        rows: list[dict[str, Any]] = []
        if not isinstance(source, list):
            return rows
        for item in source:
            if not isinstance(item, dict):
                continue
            pid = (
                item.get("name")
                or item.get("p-id")
                or item.get("id")
                or item.get("propertyId")
            )
            label = (
                item.get("label")
                or item.get("title")
                or item.get("text")
                or item.get("uiType")
                or ""
            )
            rules = item.get("rules") if isinstance(item.get("rules"), dict) else {}
            required = bool(
                item.get("required")
                or item.get("isRequired")
                or rules.get("required")
            )
            rows.append(
                {
                    "id": str(pid) if pid is not None else "",
                    "label": strip_star(str(label)),
                    "required": required,
                    "uiType": item.get("uiType") or item.get("type"),
                    "raw": item,
                }
            )
        return rows

    return {
        "fields": fields if isinstance(fields, list) else list(fields),
        "global": {
            "catId": global_model.get("catId"),
            "id": global_model.get("id"),
            "itemId": global_model.get("id") or global_model.get("itemId"),
            "k": global_model.get("k"),
            "dbDraftId": global_model.get("dbDraftId"),
            "roleType": global_model.get("roleType"),
            "tmSpuPublishType": global_model.get("tmSpuPublishType"),
            "scUrlDataComp": global_model.get("scUrlDataComp"),
            "scmExtendInfo": global_model.get("scmExtendInfo"),
        },
        "form_values": form_values,
        "keyProp": _prop_labels("keyProp"),
        "bindProp": _prop_labels("bindProp"),
        "itemProp": _prop_labels("itemProp"),
        "request": {
            "draftSubmit": request.get("draftSubmit"),
            "submit": request.get("submit"),
            "previewDraft": request.get("previewDraft")
            or request.get("previewDraftSubmit"),
        },
        "models": models,
        "window_json": window_json,
    }


def strip_star(label: str) -> str:
    return str(label or "").strip().strip("*").strip()


def fetch_publish_schema(
    client: TmallClient,
    cat_id: str,
    *,
    publish_url: str | None = None,
    extra_query: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """GET publish.htm → 解析 schema 摘要。

    优先用 ``ai/submit.htm`` 返回的绝对 ``publish_url``（含 kp/paramCacheId）；
    否则自拼 ``catId`` + AI 入口标记。
    """
    cid = str(cat_id or "").strip()
    if not cid:
        raise PublishError("fetch_publish_schema 需要 cat_id")
    if publish_url and str(publish_url).strip():
        path = str(publish_url).strip()
    else:
        query: dict[str, Any] = {
            "catId": cid,
            "fromAICategory": "true",
            "fromAIPublish": "true",
            "newRouter": "1",
        }
        if extra_query:
            query.update(extra_query)
        path = f"{PUBLISH_PATH}?{urlencode(query)}"
    resp = client.get(
        path,
        headers={
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    html = resp.text or ""
    if client.looks_like_login_page(html, str(resp.url)):
        raise PublishError("打开 publish.htm 像未登录，请重新导出 Session")
    if resp.status_code >= 400:
        raise PublishError(f"publish.htm HTTP {resp.status_code}")
    window_json = extract_window_json(html)
    summary = summarize_schema(window_json)
    summary["publish_url"] = str(resp.url)
    summary["cat_id"] = cid
    return summary
