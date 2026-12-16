"""按一二三级类目中文名解析叶子类目 ID。

接口（发布页同源，Cookie Session 即可，多数情况无需 a_bogus）
--------------------------------------------------------------
- ``GET /product/tproduct/categoryOptionsN?cid=<父ID>``
  返回子类目列表：id / name / level / is_leaf / enable …
  ``cid=0`` 取一级类目。
- ``GET /product/tproduct/searchCategoryN?key=<关键词>``
  返回候选叶子及 first/second/third_name，用作路径匹配失败时的回退。

用法
----
用户给「一级 / 二级 / 三级」中文名 → ``resolve_category_by_names`` →
得到 ``category_id``（叶子 ID，供 getSchema / 上架使用）。
"""

from __future__ import annotations

# typing：类目节点与解析结果。
from typing import Any

from ..client import DoudianClient
from .product import ProductApiError

_CATEGORY_OPTIONS_PATH = "/product/tproduct/categoryOptionsN"
_SEARCH_CATEGORY_PATH = "/product/tproduct/searchCategoryN"


def _norm_name(name: str) -> str:
    """名称归一：去首尾空白，便于匹配。"""
    return (name or "").strip()


def _names_equal(a: str, b: str) -> bool:
    return _norm_name(a) == _norm_name(b)


def _name_segments(name: str) -> list[str]:
    """类目名按 ``/`` 切开（抖店常见「儿童肚兜/肚围/护脐带」）。"""
    return [p.strip() for p in _norm_name(name).split("/") if p.strip()]


def _names_match(query: str, platform: str) -> bool:
    """查询名是否命中平台名。

    优先级在 ``_pick_by_name`` 里用打分体现；这里只做「能否算同一类」：
    - 全等
    - 平台名用 ``/`` 分段后任一段等于查询名（``儿童肚兜`` ↔ ``儿童肚兜/肚围/护脐带``）
    - 平台名以 ``查询名/`` 开头
    """
    q = _norm_name(query)
    p = _norm_name(platform)
    if not q or not p:
        return False
    if q == p:
        return True
    segs = _name_segments(p)
    if q in segs:
        return True
    if p.startswith(q + "/"):
        return True
    # 反向：飞书偶发写成全名，平台列表是短名
    if p in _name_segments(q) or q.startswith(p + "/"):
        return True
    return False


def _match_score(query: str, platform: str) -> int:
    """越大越优先：全等 > 分段精确 > 前缀。"""
    q = _norm_name(query)
    p = _norm_name(platform)
    if not q or not p:
        return 0
    if q == p:
        return 100
    if q in _name_segments(p) or p in _name_segments(q):
        return 80
    if p.startswith(q + "/") or q.startswith(p + "/"):
        return 60
    return 0


def _is_usable(node: dict[str, Any]) -> bool:
    """对齐前端过滤：enable 且 industry_status 不是 2/3。"""
    enable = node.get("enable")
    if enable not in {1, True, "1"}:
        return False
    status = node.get("industry_status", node.get("industryStatus", 0))
    try:
        status_i = int(status)
    except (TypeError, ValueError):
        status_i = 0
    return status_i not in {2, 3}


def list_category_children(
    client: DoudianClient,
    cid: int | str = 0,
) -> list[dict[str, Any]]:
    """拉取父类目下的子节点（``cid=0`` 为一级）。"""
    path = _CATEGORY_OPTIONS_PATH
    # 对齐发布页的类目展示范围。逐级查询时仅改变父节点，保留同一过滤条件。
    resp = client.get(path, params={"cid": str(cid), "display_all": "0"})
    if not resp.content:
        raise ProductApiError(
            f"{path} 空响应",
            path=path,
        )
    try:
        body = resp.json()
    except ValueError as exc:
        raise ProductApiError(f"{path} 非 JSON", path=path) from exc
    code = body.get("code", body.get("st"))
    if code is not None and str(code) not in {"0", "0.0"}:
        raise ProductApiError(
            f"{path} 失败: code={code} msg={body.get('msg')}",
            code=code,
            body=body,
            path=path,
        )
    data = body.get("data") or []
    if not isinstance(data, list):
        raise ProductApiError(f"{path} data 不是列表", body=body, path=path)
    return [x for x in data if isinstance(x, dict)]


def search_category(
    client: DoudianClient,
    keyword: str,
) -> list[dict[str, Any]]:
    """按关键词搜索类目（参数名 ``key``，对齐前端 searchKey）。"""
    path = _SEARCH_CATEGORY_PATH
    resp = client.get(path, params={"key": _norm_name(keyword)})
    if not resp.content:
        raise ProductApiError(f"{path} 空响应", path=path)
    try:
        body = resp.json()
    except ValueError as exc:
        raise ProductApiError(f"{path} 非 JSON", path=path) from exc
    code = body.get("code", body.get("st"))
    if code is not None and str(code) not in {"0", "0.0"}:
        raise ProductApiError(
            f"{path} 失败: code={code} msg={body.get('msg')}",
            code=code,
            body=body,
            path=path,
        )
    data = body.get("data") or []
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, dict)]


def _pick_by_name(
    nodes: list[dict[str, Any]],
    name: str,
    *,
    level_label: str,
) -> dict[str, Any]:
    """在子节点里按名称选取；支持 ``短名`` 命中 ``短名/别名/…``。"""
    usable = [n for n in nodes if _is_usable(n)]
    pool = usable or nodes
    scored: list[tuple[int, dict[str, Any]]] = []
    for node in pool:
        pname = str(node.get("name") or "")
        sc = _match_score(name, pname)
        if sc > 0:
            scored.append((sc, node))
    if not scored:
        names = [str(n.get("name") or "") for n in pool[:20]]
        raise ProductApiError(
            f"未找到{level_label}类目「{_norm_name(name)}」。可选示例: {names}"
        )
    scored.sort(key=lambda t: t[0], reverse=True)
    best_score = scored[0][0]
    tops = [n for sc, n in scored if sc == best_score]
    if len(tops) > 1:
        # 同分歧义：仍无法唯一确定
        names = [str(n.get("name") or "") for n in tops[:10]]
        raise ProductApiError(
            f"{level_label}类目「{_norm_name(name)}」匹配到多项，请写全名。"
            f"候选: {names}"
        )
    return tops[0]


def resolve_category_by_names(
    client: DoudianClient,
    level1: str,
    level2: str,
    level3: str,
    level4: str | None = None,
    *,
    use_search_fallback: bool = True,
) -> dict[str, Any]:
    """用一二三级（可选四级）中文名解析叶子 ``category_id``。

    返回字段：
    - ``category_id`` / ``category_leaf_id``：叶子 ID（上架用这个）
    - ``path``：各级 {id,name,level,is_leaf}
    - ``source``：``walk`` 或 ``search``
    """
    l1 = _norm_name(level1)
    l2 = _norm_name(level2)
    l3 = _norm_name(level3)
    l4 = _norm_name(level4) if level4 else ""
    if not (l1 and l2 and l3):
        raise ValueError("level1/level2/level3 均不能为空")

    try:
        return _resolve_by_walk(client, l1, l2, l3, l4 or None)
    except ProductApiError as walk_err:
        if not use_search_fallback:
            raise
        try:
            return _resolve_by_search(client, l1, l2, l3, l4 or None)
        except ProductApiError as search_err:
            raise ProductApiError(
                f"按名称解析类目失败。逐级: {walk_err}；搜索回退: {search_err}"
            ) from search_err


def _resolve_by_walk(
    client: DoudianClient,
    l1: str,
    l2: str,
    l3: str,
    l4: str | None,
) -> dict[str, Any]:
    path_nodes: list[dict[str, Any]] = []

    n1 = _pick_by_name(list_category_children(client, 0), l1, level_label="一级")
    path_nodes.append(n1)
    n2 = _pick_by_name(
        list_category_children(client, n1["id"]), l2, level_label="二级"
    )
    path_nodes.append(n2)
    n3 = _pick_by_name(
        list_category_children(client, n2["id"]), l3, level_label="三级"
    )
    path_nodes.append(n3)

    leaf = n3
    if l4:
        if n3.get("is_leaf") in {1, True, "1"}:
            raise ProductApiError(
                f"三级「{l3}」已是叶子，不应再传四级「{l4}」"
            )
        n4 = _pick_by_name(
            list_category_children(client, n3["id"]), l4, level_label="四级"
        )
        path_nodes.append(n4)
        leaf = n4
    elif n3.get("is_leaf") not in {1, True, "1"}:
        # 三级仍非叶子：自动若仅 1 个子节点可继续，否则要求用户给四级
        children = list_category_children(client, n3["id"])
        usable = [c for c in children if _is_usable(c)]
        if len(usable) == 1 and usable[0].get("is_leaf") in {1, True, "1"}:
            path_nodes.append(usable[0])
            leaf = usable[0]
        else:
            raise ProductApiError(
                f"三级「{l3}」不是叶子类目，请再传 level4。"
                f"子类目示例: {[c.get('name') for c in usable[:10]]}"
            )

    leaf_id = leaf.get("id")
    if leaf_id is None:
        raise ProductApiError("叶子节点缺少 id")
    return {
        "category_id": leaf_id,
        "category_leaf_id": leaf_id,
        "path": [
            {
                "id": n.get("id"),
                "name": n.get("name"),
                "level": n.get("level"),
                "is_leaf": n.get("is_leaf"),
            }
            for n in path_nodes
        ],
        "source": "walk",
    }


def _resolve_by_search(
    client: DoudianClient,
    l1: str,
    l2: str,
    l3: str,
    l4: str | None,
) -> dict[str, Any]:
    """用三级名（或四级名）搜索，再校验一二三级路径。"""
    keyword = l4 or l3
    hits = search_category(client, keyword)
    if not hits:
        raise ProductApiError(f"搜索无结果: key={keyword}")

    scored: list[tuple[int, dict[str, Any]]] = []
    for hit in hits:
        if not _names_match(l1, str(hit.get("first_name") or "")):
            continue
        if not _names_match(l2, str(hit.get("second_name") or "")):
            continue
        third = str(hit.get("third_name") or hit.get("name") or "")
        if not _names_match(l3, third):
            continue
        if l4 and not _names_match(l4, str(hit.get("fourth_name") or "")):
            continue
        if hit.get("is_leaf") not in {1, True, "1"}:
            continue
        # 用三级（及可选四级）匹配分排序；全等优先
        sc = _match_score(l3, third)
        if l4:
            sc += _match_score(l4, str(hit.get("fourth_name") or ""))
        scored.append((sc, hit))

    matched: dict[str, Any] | None = None
    if scored:
        scored.sort(key=lambda t: t[0], reverse=True)
        best = scored[0][0]
        tops = [h for sc, h in scored if sc == best]
        if len(tops) == 1:
            matched = tops[0]
        else:
            sample = [
                f"{h.get('first_name')}>{h.get('second_name')}>{h.get('third_name')}"
                for h in tops[:5]
            ]
            raise ProductApiError(
                f"搜索命中多项路径，请写全名。候选: {sample}"
            )

    if matched is None:
        sample = [
            f"{h.get('first_name')}>{h.get('second_name')}>{h.get('third_name')}"
            for h in hits[:5]
        ]
        path_s = f"{l1}>{l2}>{l3}" + (f">{l4}" if l4 else "")
        raise ProductApiError(
            f"搜索结果中无匹配路径 {path_s}。候选: {sample}"
        )

    leaf_id = (
        matched.get("id")
        or matched.get("third_cid")
        or matched.get("fourth_cid")
        or matched.get("category_leaf_id")
    )
    if l4 and matched.get("fourth_cid"):
        leaf_id = matched.get("fourth_cid")
    if leaf_id is None:
        raise ProductApiError("搜索命中项缺少叶子 id", body=matched)

    return {
        "category_id": leaf_id,
        "category_leaf_id": leaf_id,
        "path": [
            {"id": matched.get("first_cid"), "name": matched.get("first_name"), "level": 1},
            {"id": matched.get("second_cid"), "name": matched.get("second_name"), "level": 2},
            {"id": matched.get("third_cid"), "name": matched.get("third_name"), "level": 3},
            *(
                [
                    {
                        "id": matched.get("fourth_cid"),
                        "name": matched.get("fourth_name"),
                        "level": 4,
                    }
                ]
                if matched.get("fourth_cid")
                else []
            ),
        ],
        "source": "search",
        "raw": matched,
    }
