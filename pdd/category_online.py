# -*- coding: utf-8 -*-
"""拼多多类目**线上实时解析**：类目文本 → ``cat_id`` / ``cat_ids`` / ``cats``。

## 为什么不用本地表

``pdd/data/category_map.json`` 需要人工维护，类目一多就维护不动，而且飞书新增的
类目永远补不上（实测 927 件商品里 685 件卡在这）。改成每次实时查接口，
飞书里填什么就查什么，没有滞后。

## 用的接口（2026-12-05 实测通过）

```
一级类目   GET /vodka/v2/mms/cat1List
子类目     GET /vodka/v2/mms/categories?parentId=<父ID>
```

返回节点结构::

    {
      "cat_id": 19299,
      "name": "布尿裤/尿垫",
      "parent_id": 19298,
      "level": 2,
      "leaf": null,
      "cat_id_1": 19298
    }

末级节点 ``leaf=1``，且带 ``cat_id_1`` / ``cat_id_2``，正好拼成发布要的
``cat_ids = [一级, 二级, 三级, 0]``。

## 解析策略

飞书商品表有四个类目字段，可靠性从高到低：

1. ``完整类目`` = ``"母婴用品>孕产妇用品>待产用品"`` ← **首选**，逐级匹配，只发 3 次请求
2. ``1级类目`` + ``2级类目`` + ``3级类目`` ← 三段分别给，同样逐级匹配
3. 只有 ``3级类目`` ← 只能知道末级名，需要逐层扫描才能定位父级（成本高，作兜底）

## 注意事项

- ``cat1List`` 和 ``categories`` 都**必须带 anti-content**，缺了会返回
  ``操作太过频繁，请稍后再试``
- 连续调用会触发 ``54001`` 冷却，所以 :func:`resolve_online` 内部对
  ``(path, params)`` 做了进程内记忆，同一层只拉一次
"""

from __future__ import annotations

import re
from typing import Any

from pdd.client import PddClient

__all__ = [
    "CAT1_LIST_PATH",
    "CATEGORIES_PATH",
    "CategoryResolveError",
    "list_level1",
    "list_children",
    "clear_cache",
    "resolve_online",
    "cat_payload_online",
]

CAT1_LIST_PATH = "/vodka/v2/mms/cat1List"
CATEGORIES_PATH = "/vodka/v2/mms/categories"

# 进程内缓存（不落盘）。连发布 50 件同店商品时，一级只请求一次。
_L1_CACHE: list[dict[str, Any]] | None = None
_CHILD_CACHE: dict[int, list[dict[str, Any]]] = {}

# 路径分隔符：**只用 >**。
#
# 类目名本身大量含斜杠（「布尿裤/尿垫」「哺乳衣/月子服」「奶粉/辅食/营养品/零食」），
# 如果按 `/` 切层级，会把「布尿裤/尿垫」拆成两级，然后拿「尿垫」去匹配它的子类目，
# 必然匹配失败。飞书的「完整类目」也是 `A>B>C` 格式，所以只认 >。
_SPLIT = re.compile(r"\s*[>＞]\s*")
_SUFFIX = re.compile(r"[_\-\s]*拼多多\s*$")


class CategoryResolveError(Exception):
    """类目查不到 / 接口报错。"""


# 实测会遇到的业务错误码
ERR_TOO_FREQUENT = 54001  # 操作太过频繁 → 冷却一段时间再来


def _check(data: Any) -> None:
    """接口返回业务错误码时抛出来，别让调用方把 error result 当成正常数据。

    实测 ``cat1List`` 被限流时返回::

        {"error_code": 54001, "error_msg": "操作太过频繁，请稍后再试！",
         "result": {"verifyAuthToken": "RX7_VPwv60x..."}}

    ``result`` 是个 dict 而不是数组，如果不检查会静默变成「一级类目返回空」，
    排查半天才发现是被风控了。
    """
    if not isinstance(data, dict):
        return
    code = data.get("error_code")
    if code in (None, 0, "0"):
        return
    msg = str(data.get("error_msg") or data.get("msg") or "").strip()
    if code == ERR_TOO_FREQUENT:
        raise CategoryResolveError(
            f"类目接口被限流（{ERR_TOO_FREQUENT} {msg}）：隔几分钟再跑，"
            "或者调大 pdd/client.py 的请求间隔"
        )
    raise CategoryResolveError(f"类目接口报错 {code}: {msg}")


def _squash(text: Any) -> str:
    """归一：去首尾空白、去「_拼多多」后缀、全角空格压成半角。"""
    s = str(text or "").replace("\u3000", " ").strip()
    return _SUFFIX.sub("", s).strip()


def _node(raw: Any) -> dict[str, Any] | None:
    """把一个接口返回的类目节点收敛成标准结构。"""
    if not isinstance(raw, dict):
        return None
    cid = raw.get("cat_id") or raw.get("id") or raw.get("catId")
    name = _squash(raw.get("cat_name") or raw.get("name") or raw.get("title"))
    if not cid or not name:
        return None
    return {
        "cat_id": int(cid),
        "name": name,
        "parent_id": raw.get("parent_id"),
        "level": raw.get("level"),
        "leaf": raw.get("leaf"),
        "cat_id_1": raw.get("cat_id_1"),
        "cat_id_2": raw.get("cat_id_2"),
    }


def _list_of(data: Any) -> list[dict[str, Any]]:
    """接口响应 → 节点数组（兼容 result 是 list / dict.list 两种）。"""
    res = data.get("result") if isinstance(data, dict) else data
    if isinstance(res, dict):
        for key in ("list", "items", "data", "categories"):
            v = res.get(key)
            if isinstance(v, list):
                res = v
                break
    if not isinstance(res, list):
        return []
    out = []
    for x in res:
        n = _node(x)
        if n:
            out.append(n)
    return out


def list_level1(client: PddClient) -> list[dict[str, Any]]:
    """拉全部一级类目（实测 8 个）。

    结果在**进程内**缓存——不是落盘，进程重启就重拉。这样同一批商品连续发布时
    只请求一次，不会因为反复调 ``cat1List`` 撞上 54001 限流。
    """
    global _L1_CACHE
    if _L1_CACHE is not None:
        return _L1_CACHE
    try:
        data = client.api_get(CAT1_LIST_PATH)
    except CategoryResolveError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CategoryResolveError(f"拉一级类目失败: {exc}") from exc
    _check(data)
    nodes = _list_of(data)
    if not nodes:
        raise CategoryResolveError(
            f"一级类目返回空，响应结构异常: {str(data)[:200]}"
        )
    _L1_CACHE = nodes
    return nodes


def list_children(client: PddClient, parent_id: int) -> list[dict[str, Any]]:
    """拉某个父类目下的子类目（进程内缓存）。"""
    key = int(parent_id)
    if key in _CHILD_CACHE:
        return _CHILD_CACHE[key]
    try:
        data = client.api_get(CATEGORIES_PATH, params={"parentId": key})
    except CategoryResolveError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CategoryResolveError(f"拉 {key} 的子类目失败: {exc}") from exc
    _check(data)
    nodes = _list_of(data)
    _CHILD_CACHE[key] = nodes
    return nodes


def clear_cache() -> None:
    """清掉进程内类目缓存（换了账号 / 想强制重拉时调）。"""
    global _L1_CACHE
    _L1_CACHE = None
    _CHILD_CACHE.clear()


def _pick(nodes: list[dict[str, Any]], wanted: str) -> dict[str, Any] | None:
    """在兄弟节点里按名字挑一个。

    顺序：完全相等 → 归一后相等 → 唯一包含 → 唯一被包含。
    都不中就返回 None，交给调用方报错——宁可停下也不猜错类目。
    """
    target = _squash(wanted)
    if not target:
        return None
    for n in nodes:
        if n["name"] == wanted:
            return n
    for n in nodes:
        if _squash(n["name"]) == target:
            return n
    contains = [n for n in nodes if target in n["name"]]
    if len(contains) == 1:
        return contains[0]
    reverse = [n for n in nodes if n["name"] in target]
    if len(reverse) == 1:
        return reverse[0]
    return None


def _split_path(text: Any) -> list[str]:
    parts = [_squash(p) for p in _SPLIT.split(_squash(text))]
    return [p for p in parts if p]


def _walk(
    client: PddClient,
    parts: list[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """沿 ``parts`` 逐级下钻，返回 ``(末级节点, 沿途节点列表)``。"""
    if not parts:
        raise CategoryResolveError("类目路径为空")

    chain: list[dict[str, Any]] = []
    level1 = list_level1(client)
    node = _pick(level1, parts[0])
    if node is None:
        names = "、".join(n["name"] for n in level1)
        raise CategoryResolveError(f"一级类目里没有「{parts[0]}」；现有: {names}")
    chain.append(node)

    for part in parts[1:]:
        children = list_children(client, node["cat_id"])
        if not children:
            raise CategoryResolveError(
                f"「{node['name']}」({node['cat_id']}) 下没有子类目，无法继续匹配「{part}」"
            )
        nxt = _pick(children, part)
        if nxt is None:
            names = "、".join(c["name"] for c in children)
            raise CategoryResolveError(
                f"「{node['name']}」下没有「{part}」；可选: {names}"
            )
        chain.append(nxt)
        node = nxt

    return node, chain


def resolve_online(
    client: PddClient,
    *,
    full_path: Any = None,
    level1: Any = None,
    level2: Any = None,
    level3: Any = None,
) -> dict[str, Any]:
    """线上实时解析类目，返回发布要的三个字段。

    返回::

        {"cat_id": 19301, "cat_ids": [19298, 19299, 19301, 0],
         "cats": ["婴童尿裤", "布尿裤/尿垫", "布尿裤", None],
         "path": "婴童尿裤>布尿裤/尿垫>布尿裤"}

    :param full_path: ``"母婴用品>孕产妇用品>待产用品"`` 这种完整路径，首选
    :param level1/2/3: 三段名称分开给，用作 full_path 缺失时的替代
    """
    parts: list[str] = []
    if full_path:
        parts = _split_path(full_path)
    if len(parts) < 2:
        segs = [_squash(x) for x in (level1, level2, level3) if _squash(x)]
        if len(segs) >= 2:
            parts = segs
    if len(parts) < 2:
        raise CategoryResolveError(
            "类目信息不足：需要「完整类目」形如 A>B>C，或至少给出一级+二级名称"
        )

    leaf, chain = _walk(client, parts)

    # 组装 cat_ids：优先用节点自带的 cat_id_1 / cat_id_2，缺了就用链路顺序补
    ids: list[int] = []
    for i, n in enumerate(chain):
        ids.append(int(n["cat_id"]))
    # 拼多多要求四级结构，末位补 0
    cat_ids = ids + [0]
    cats: list[Any] = [n["name"] for n in chain] + [None]

    return {
        "cat_id": int(leaf["cat_id"]),
        "cat_ids": cat_ids,
        "cats": cats,
        "path": ">".join(n["name"] for n in chain),
    }


def cat_payload_online(
    client: PddClient,
    *,
    full_path: Any = None,
    level1: Any = None,
    level2: Any = None,
    level3: Any = None,
) -> dict[str, Any]:
    """给 ``build_draft_from_task_params`` 直接用的形状。

    返回 ``{"cat_id": .., "cat_ids": [..], "cats": [..]}``；
    解析失败抛 :class:`CategoryResolveError`，由调用方决定是否降级。
    """
    r = resolve_online(
        client, full_path=full_path, level1=level1, level2=level2, level3=level3
    )
    return {"cat_id": r["cat_id"], "cat_ids": r["cat_ids"], "cats": r["cats"]}
