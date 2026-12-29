# -*- coding: utf-8 -*-
"""天猫发布类目：按中文路径递归 ``categorySelectChildren`` 到叶子 catId。

设计取舍
--------
- 对齐影刀 process26「选类目」，但**不点 UI**：纯 GET
  ``/router/asyncOpt.htm?optType=categorySelectChildren``。
- 一级不传 ``catId``；下钻传父节点 ``id``（与 PUBLISH_PROBE 一致）。
- 名称匹配：精确 → 去空白精确 → 唯一包含；多项歧义则报错，避免误发类目。

相关知识点
----------
- 叶子标记：响应项 ``leaf=true``；发布页要用叶子 ``id`` 作 ``publish.htm?catId=``
- ``isAuthorized``：店铺无权限时仍可能出现在列表，选中后发布页会拦
"""

from __future__ import annotations

# typing：客户端与返回结构。
from typing import Any

# TmallClient：带 Cookie 的 Session；CATEGORY_CHILDREN_PATH 是探活确认的路径。
from ..client import CATEGORY_CHILDREN_PATH, TmallClient
from .category_page import PublishError

__all__ = [
    "list_category_children",
    "resolve_leaf_cat_id",
]


def _norm_name(name: str) -> str:
    return str(name or "").strip().replace(" ", "").replace("　", "")


def list_category_children(
    client: TmallClient,
    parent_cat_id: str | int | None = None,
) -> list[dict[str, Any]]:
    """拉某一级类目子节点；``parent_cat_id`` 为空则一级列表。"""
    params: dict[str, Any] = {}
    if parent_cat_id not in (None, "", 0, "0"):
        params["catId"] = str(parent_cat_id)
    resp = client.get(
        CATEGORY_CHILDREN_PATH,
        params=params or None,
        headers={"x-requested-with": "XMLHttpRequest"},
    )
    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise PublishError(
            f"类目接口非 JSON（HTTP {resp.status_code}）：{exc}"
        ) from None
    if not isinstance(body, dict) or not body.get("success"):
        raise PublishError(f"类目接口失败：{str(body)[:240]}")
    data = body.get("data") or {}
    rows = data.get("dataSource") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise PublishError("类目接口缺少 dataSource")
    return [r for r in rows if isinstance(r, dict)]


def _pick_by_name(
    rows: list[dict[str, Any]],
    name: str,
    *,
    level_label: str,
) -> dict[str, Any]:
    want = _norm_name(name)
    if not want:
        raise PublishError(f"{level_label}类目名为空")
    exact = [
        r
        for r in rows
        if _norm_name(str(r.get("name") or "")) == want
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        names = [str(r.get("name") or "") for r in exact[:8]]
        raise PublishError(
            f"{level_label}类目「{name}」匹配多项：{names}"
        )
    contains = [
        r
        for r in rows
        if want in _norm_name(str(r.get("name") or ""))
        or _norm_name(str(r.get("name") or "")) in want
    ]
    if len(contains) == 1:
        return contains[0]
    if len(contains) > 1:
        names = [str(r.get("name") or "") for r in contains[:8]]
        raise PublishError(
            f"{level_label}类目「{name}」模糊匹配多项：{names}"
        )
    avail = [str(r.get("name") or "") for r in rows[:20]]
    raise PublishError(
        f"{level_label}类目「{name}」未找到；候选示例：{avail}"
    )


def resolve_leaf_cat_id(
    client: TmallClient,
    path_names: list[str],
) -> dict[str, Any]:
    """按路径中文名递归到叶子，返回 ``cat_id`` / ``path`` / ``leaf``。"""
    names = [str(n).strip() for n in (path_names or []) if str(n).strip()]
    if not names:
        raise PublishError("类目路径为空")

    path_nodes: list[dict[str, Any]] = []
    parent: str | int | None = None
    current: dict[str, Any] | None = None

    for idx, name in enumerate(names):
        level_label = f"第{idx + 1}级"
        children = list_category_children(client, parent)
        current = _pick_by_name(children, name, level_label=level_label)
        path_nodes.append(
            {
                "id": current.get("id"),
                "name": current.get("name"),
                "leaf": bool(current.get("leaf")),
                "path": current.get("path"),
                "isAuthorized": current.get("isAuthorized"),
            }
        )
        parent = current.get("id")

    assert current is not None
    # 路径写完仍非叶子：若唯一子叶子则自动下钻一层（对齐抖店 walk 容错）。
    while not bool(current.get("leaf")):
        children = list_category_children(client, current.get("id"))
        usable = [c for c in children if isinstance(c, dict)]
        leaves = [c for c in usable if c.get("leaf")]
        if len(leaves) == 1:
            current = leaves[0]
            path_nodes.append(
                {
                    "id": current.get("id"),
                    "name": current.get("name"),
                    "leaf": True,
                    "path": current.get("path"),
                    "auto": True,
                }
            )
            continue
        if len(usable) == 1 and usable[0].get("leaf"):
            current = usable[0]
            path_nodes.append(
                {
                    "id": current.get("id"),
                    "name": current.get("name"),
                    "leaf": True,
                    "path": current.get("path"),
                    "auto": True,
                }
            )
            continue
        raise PublishError(
            f"类目「{current.get('name')}」非叶子且无法唯一下钻；"
            f"请补全飞书完整类目。当前子节点数={len(usable)}"
        )

    cat_id = str(current.get("id") or "").strip()
    if not cat_id:
        raise PublishError("叶子类目缺少 id")
    return {
        "cat_id": cat_id,
        "leaf": path_nodes[-1],
        "path": path_nodes,
        "path_names": names,
    }
