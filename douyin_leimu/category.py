"""类目中文路径解析与全类目清单遍历。

本模块只编排已有抖店类目接口，不重写 HTTP 协议：
- 二级以上完整路径交给 ``doudian.publish.category.resolve_category_by_names``；
- 一级、二级短名称或非完整路径通过 ``search_category`` 查找并核对候选，存在歧义时要求写全路径；
- 全量模式逐层调用 ``list_category_children``，只收集前端可用的叶子类目。

标准库与第三方用途：
- ``re``：切分类目路径中常见的中文/英文分隔符；
- ``time``：全量遍历时按设置节流，减少连续请求密度；
- ``typing``：说明参数与返回的数据结构。
"""

from __future__ import annotations

# re：切分 `>`、`＞`、`→` 或 `/` 等类目路径分隔符。
import re

# time：目录遍历的请求间隔。
import time

# typing：类型标注。
from typing import Any, Callable

from doudian.publish.category import list_category_children, resolve_category_by_names, search_category


class CategoryError(Exception):
    """类目名称解析失败或匹配存在歧义。"""


def split_category_path(raw: str | list[str] | tuple[str, ...]) -> list[str]:
    """把中文类目输入统一成各级名称列表。

    路径优先用 ``>``（或 ``＞``、``→``）分隔；没有这些符号时兼容 ``/``。
    抖店类目名本身可能含斜杠别名，此时建议用 JSON 的 ``levels`` 列表，或改用 ``>``。
    """
    if isinstance(raw, (list, tuple)):
        levels = [str(item or "").strip() for item in raw]
        if not levels or any(not item for item in levels):
            raise CategoryError("类目 levels 列表中存在空项")
        return levels

    text = str(raw or "").strip()
    if not text:
        raise CategoryError("类目名称为空")
    if re.search(r"[>＞→]", text):
        levels = re.split(r"\s*(?:>>|>|＞|→)\s*", text)
    elif "/" in text or "／" in text:
        levels = re.split(r"\s*[／/]\s*", text)
    else:
        levels = [text]
    levels = [item.strip() for item in levels if item.strip()]
    if not levels:
        raise CategoryError("类目名称经拆分后为空")
    if len(levels) > 4:
        raise CategoryError(
            "类目路径超过四级；类目名内含斜杠时请使用 levels 列表或 `>` 作为分隔符"
        )
    return levels


def _norm(value: Any) -> str:
    """去掉首尾空白；接口字段可能为 None，统一转成字符串。"""
    return str(value or "").strip()


def _segments(value: Any) -> list[str]:
    """类目名按斜杠别名拆段，便于匹配平台中的复合展示名。"""
    return [part.strip() for part in _norm(value).split("/") if part.strip()]


def _name_matches(query: str, platform_name: str) -> bool:
    """判断短名是否能命平台展示名，口径与现有抖店类目解析保持一致。"""
    q = _norm(query)
    p = _norm(platform_name)
    if not q or not p:
        return False
    return q == p or q in _segments(p) or p in _segments(q)


def _is_usable(node: dict[str, Any]) -> bool:
    """复刻发布页的可用类目过滤：enable 为真且行业状态不在停用集合。"""
    if node.get("enable") not in {1, True, "1"}:
        return False
    try:
        status = int(node.get("industry_status", node.get("industryStatus", 0)) or 0)
    except (TypeError, ValueError):
        status = 0
    return status not in {2, 3}


def _hit_path_nodes(hit: dict[str, Any]) -> list[dict[str, Any]]:
    """把类目搜索结果里的各级名称/ID 整理成路径节点。"""
    pairs = (
        (1, "first_cid", "first_name"),
        (2, "second_cid", "second_name"),
        (3, "third_cid", "third_name"),
        (4, "fourth_cid", "fourth_name"),
    )
    nodes: list[dict[str, Any]] = []
    for level, id_key, name_key in pairs:
        node_id = hit.get(id_key)
        name = _norm(hit.get(name_key))
        if node_id in (None, "", 0, "0") or not name:
            continue
        nodes.append(
            {
                "id": node_id,
                "name": name,
                "level": level,
                "is_leaf": True if level == 4 else hit.get("is_leaf"),
            }
        )
    return nodes


def _hit_leaf_id(hit: dict[str, Any]) -> Any:
    """提取搜索结果中的叶子 ID，四级存在时优先四级 ID。"""
    fourth = hit.get("fourth_cid")
    if fourth not in (None, "", 0, "0"):
        return fourth
    return (
        hit.get("category_leaf_id")
        or hit.get("third_cid")
        or hit.get("id")
    )


def _resolve_partial(client: Any, levels: list[str]) -> dict[str, Any]:
    """用搜索接口解析一至两级短路径；仅在唯一命中时自动选定叶子类目。"""
    hits = search_category(client, levels[-1])
    candidates: dict[str, dict[str, Any]] = {}
    for hit in hits:
        if hit.get("is_leaf") not in {1, True, "1"}:
            continue
        leaf_id = _hit_leaf_id(hit)
        nodes = _hit_path_nodes(hit)
        names = [node["name"] for node in nodes]
        if leaf_id in (None, "") or len(names) < len(levels):
            continue
        # 短路径要作为连续片段出现在完整路径中，避免只凭“女装”误选其它行业的同名层。
        matched = any(
            all(_name_matches(levels[pos], names[start + pos]) for pos in range(len(levels)))
            for start in range(0, len(names) - len(levels) + 1)
        )
        if not matched:
            continue
        key = str(leaf_id)
        candidates.setdefault(
            key,
            {
                "category_id": leaf_id,
                "category_leaf_id": leaf_id,
                "path": [
                    {
                        "id": node["id"],
                        "name": node["name"],
                        "level": node["level"],
                        "is_leaf": node["is_leaf"],
                    }
                    for node in nodes
                ],
                "source": "search",
                "raw": hit,
                "input_text": " > ".join(levels),
            },
        )

    if not candidates:
        sample = [
            " > ".join(_norm(hit.get(key)) for key in ("first_name", "second_name", "third_name", "fourth_name") if _norm(hit.get(key)))
            for hit in hits[:5]
        ]
        raise CategoryError(f"未匹配到叶子类目「{' > '.join(levels)}」；候选示例：{sample}")
    if len(candidates) > 1:
        choices = [
            f"{item['category_id']}（{' > '.join(str(n['name']) for n in item['path'])}）"
            for item in list(candidates.values())[:10]
        ]
        raise CategoryError(
            f"类目「{' > '.join(levels)}」匹配到多个叶子，请写完整中文路径：{choices}"
        )

    result = next(iter(candidates.values()))
    result["full_path"] = " > ".join(node["name"] for node in result["path"])
    return result


def resolve_category(client: Any, spec: str | list[str] | tuple[str, ...]) -> dict[str, Any]:
    """把中文类目路径解析成带叶子 ID 的标准结果。

    返回结构与现有 ``resolve_category_by_names`` 兼容，并增加：
    - ``input_text``：用户输入的路径；
    - ``full_path``：平台返回的标准中文全路径（用 `` > `` 连接）。
    """
    levels = split_category_path(spec)
    input_text = " > ".join(levels)
    if len(levels) < 3:
        return _resolve_partial(client, levels)

    resolved = resolve_category_by_names(client, *levels[:4])
    leaf_id = resolved.get("category_leaf_id") or resolved.get("category_id")
    if leaf_id in (None, ""):
        raise CategoryError("类目解析结果缺少叶子 ID")
    path = [node for node in (resolved.get("path") or []) if isinstance(node, dict)]
    full_path = " > ".join(_norm(node.get("name")) for node in path if _norm(node.get("name")))
    result = dict(resolved)
    result.update(
        {
            "category_id": leaf_id,
            "category_leaf_id": leaf_id,
            "input_text": input_text,
            "full_path": full_path or input_text,
        }
    )
    return result


def crawl_all_categories(
    client: Any,
    *,
    delay_seconds: float = 0.0,
    max_depth: int = 8,
    on_discovered: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """从一级类目开始递归收集所有可用叶子。

    单个分支接口失败只记入 ``errors``，继续处理同层其它分支，便于全量任务保留结果。
    ``seen`` 以节点 ID 去重，同时防止异常数据形成环。全量数据量较大时请适当设置
    ``delay_seconds``，避免短时间产生大量请求。
    """
    leaves: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    seen: set[str] = set()

    def wait() -> None:
        if delay_seconds > 0:
            time.sleep(delay_seconds)

    def visit(parent_id: Any, parent_path: list[dict[str, Any]], depth: int) -> None:
        if depth > max_depth:
            errors.append(
                {
                    "path": " > ".join(str(n.get("name")) for n in parent_path),
                    "error": f"类目层级超过上限 {max_depth}",
                }
            )
            return
        try:
            children = list_category_children(client, parent_id)
        except Exception as exc:  # noqa: BLE001 — 单个目录分支失败后继续其它分支
            errors.append(
                {
                    "path": " > ".join(str(n.get("name")) for n in parent_path) or "(根)",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            return
        for node in children:
            if not isinstance(node, dict) or not _is_usable(node):
                continue
            node_id = node.get("id")
            if node_id in (None, "") or str(node_id) in seen:
                continue
            seen.add(str(node_id))
            entry = {
                "id": node_id,
                "name": _norm(node.get("name")),
                "level": node.get("level") or depth,
                "is_leaf": node.get("is_leaf"),
            }
            path = [*parent_path, entry]
            is_leaf = node.get("is_leaf") in {1, True, "1"}
            if is_leaf:
                full_path = " > ".join(str(item["name"]) for item in path)
                category = {
                    "category_id": node_id,
                    "category_leaf_id": node_id,
                    "input_text": full_path,
                    "full_path": full_path,
                    "path": path,
                    "source": "walk",
                }
                leaves.append(category)
                if on_discovered is not None:
                    on_discovered(category)
                continue
            wait()
            visit(node_id, path, depth + 1)

    visit(0, [], 1)
    leaves.sort(key=lambda item: item.get("full_path") or "")
    return leaves, errors
