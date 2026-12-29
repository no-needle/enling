# -*- coding: utf-8 -*-
"""AI 类目确认：``POST /tmall/ai/submit.htm`` → 发布表 link。

设计取舍
--------
- 对齐实抓：选叶子类目后带 ``categorySelect`` + ``selectProp``（品牌等），
  响应 ``success/link`` 再进 ``publish.htm``（含 ``kp`` / ``paramCacheId``）。
- 比裸 ``publish.htm?catId=`` 更贴近真链路；草稿落库前建议先走这一步。

相关知识点
----------
- Body：``application/x-www-form-urlencoded``，字段 ``jsonBody`` + ``globalExtendInfo``
- ``selectProp`` 常含 ``p-20000`` 品牌；``p-20000~1`` 货号、``~2`` 规格文案
"""

from __future__ import annotations

# json：jsonBody。
import json

# time：startTraceId。
import time

# typing。
from typing import Any

# urllib.parse：相对 link 补全。
from urllib.parse import urljoin

from ..client import TmallClient
from .category_page import PublishError

__all__ = ["ai_category_submit"]


def ai_category_submit(
    client: TmallClient,
    *,
    cat_id: str | int,
    category_name: str,
    path_names: list[str],
    id_path: list[int] | None = None,
    brand_value: int | None = None,
    brand_text: str = "哇爱",
    outer_hint: str = "",
    spec_hint: str = "正常规格",
    start_trace_id: str | None = None,
) -> dict[str, Any]:
    """确认 AI 类目并返回 publish.htm 绝对 URL。"""
    cid = int(cat_id) if str(cat_id).isdigit() else cat_id
    names = [str(n).strip() for n in (path_names or []) if str(n).strip()]
    select_prop: dict[str, Any] = {}
    if brand_value is not None:
        select_prop["p-20000"] = {"value": brand_value, "text": brand_text}
    if outer_hint:
        select_prop["p-20000~1"] = outer_hint
    if spec_hint:
        select_prop["p-20000~2"] = spec_hint

    payload = {
        "categorySelect": {
            "id": cid,
            "name": category_name,
            "path": names,
            "idpath": id_path or [],
            "publish": True,
            "isBrand": False,
            "leaf": True,
            "submitId": cid,
            "isAuthorized": True,
        },
        "selectProp": select_prop,
    }
    form = {
        "jsonBody": json.dumps(payload, ensure_ascii=False),
        "globalExtendInfo": json.dumps(
            {
                "startTraceId": start_trace_id
                or f"py-{int(time.time() * 1000)}"
            },
            ensure_ascii=False,
        ),
    }
    resp = client.post(
        "/tmall/ai/submit.htm",
        data=form,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "x-requested-with": "XMLHttpRequest",
            "Accept": "application/json, text/plain, */*",
            "Referer": f"https://{client.domain}/tmall/ai/category.htm",
            "Origin": f"https://{client.domain}",
            "bx-v": "2.5.37",
        },
    )
    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise PublishError(
            f"ai/submit.htm 非 JSON（HTTP {resp.status_code}）：{exc}"
        ) from None
    if not isinstance(body, dict) or not body.get("success"):
        raise PublishError(f"ai/submit.htm 失败：{str(body)[:240]}")
    link = str(body.get("link") or "").strip()
    if not link:
        raise PublishError("ai/submit.htm 成功但无 link")
    if link.startswith("//"):
        link = "https:" + link
    elif link.startswith("/"):
        link = urljoin(f"https://{client.domain}/", link.lstrip("/"))
    return {"ok": True, "link": link, "raw": body}
