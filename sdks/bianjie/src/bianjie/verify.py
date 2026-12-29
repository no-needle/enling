"""抖音词根单条验证编排（纯接口，不写飞书）。

职责
----
对齐影刀「运营-全配置-抖音-词根采集」中 A3 相关数据获取：
1. 调 DY 词根归类接口
2. 按手动配置的需求类型在本地筛选词根（接口不能按类型过滤时的方案 C）
3. 用筛选后的词根打 DY 关键词接口
4. 返回结构化结果供 CLI 打印 / 落盘

本阶段不做：全类目循环、飞书写表、双向关联。

知识点
------
- 归类响应常见 `keyWordVoList`；词根字段多为 `rootWord`
- 需求类型：前端用 demand id 列表；页面文案为「定制需求」等。本地同时支持
  `demand_id`、以及 `需求类型` / `demandType` / `demandNames` 等字符串字段匹配
"""

from __future__ import annotations

from typing import Any, Protocol

# 前端 ProductMain 需求分类：{label, id}（全部需求 id=-1 不在此表）
DEMAND_ID_TO_NAME: dict[int, str] = {
    0: "品类需求",
    1: "人群需求",
    2: "属性需求",
    3: "功能需求",
    4: "场景需求",
    5: "品牌需求",
    6: "定制需求",
    7: "风格需求",
    8: "其他需求",
}


class _DemandClient(Protocol):
    def root_key_list_by_dy(self, **kwargs: Any) -> Any: ...

    def get_dy_keyword_by_root(self, **kwargs: Any) -> Any: ...


def normalize_root_list(payload: Any) -> list[dict[str, Any]]:
    """把 rootKeyList* 解密结果规整为词根 dict 列表。"""
    if payload is None:
        return []
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("keyWordVoList", "radixWordList", "list", "data"):
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
        # 单条对象
        if "rootWord" in payload or "root" in payload:
            return [payload]
    return []


def group_roots_by_demand(payload: Any) -> dict[str, dict[str, Any]]:
    """按 demand id 分组词根，键为中文需求分类名。

    对齐前端标签：0 品类 … 8 其他。

    返回示例::

        {
          "品类需求": {"demand_id": 0, "rootWord": ["牙胶", "磨牙棒"]},
          "品牌需求": {"demand_id": 5, "rootWord": ["世喜"]},
        }

    多 id 的词根会进入多个组；同组 rootWord 按首次出现去重保序。
    """
    rows = normalize_root_list(payload)
    buckets: dict[int, list[str]] = {}
    seen: dict[int, set[str]] = {}

    for row in rows:
        word = root_word_of(row)
        if not word:
            continue
        demand = row.get("demand") or row.get("demandIds") or []
        if not isinstance(demand, list):
            demand = [demand]
        for did in demand:
            if did is None:
                continue
            try:
                did_i = int(did)
            except (TypeError, ValueError):
                continue
            if did_i not in buckets:
                buckets[did_i] = []
                seen[did_i] = set()
            if word not in seen[did_i]:
                seen[did_i].add(word)
                buckets[did_i].append(word)

    out: dict[str, dict[str, Any]] = {}
    for did_i in sorted(buckets.keys()):
        name = DEMAND_ID_TO_NAME.get(did_i, f"需求{did_i}")
        out[name] = {"demand_id": did_i, "rootWord": buckets[did_i]}
    return out


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                for k in ("name", "label", "需求类型", "demandType"):
                    if item.get(k):
                        out.append(str(item[k]))
                        break
        return out
    return [str(value)]


def filter_roots_by_demand(
    roots: list[dict[str, Any]],
    *,
    demand_type: str,
    demand_id: int | None = None,
) -> list[dict[str, Any]]:
    """按需求类型本地筛选词根。

    优先：显式 demand_id ∈ root['demand']
    其次：需求类型相关字符串字段包含 demand_type（或去掉「需求」后缀的短名）
    """
    if not roots:
        return []
    if demand_id is not None:
        matched = []
        for row in roots:
            demand = row.get("demand") or row.get("demandIds") or []
            if isinstance(demand, list) and demand_id in demand:
                matched.append(row)
            elif demand == demand_id:
                matched.append(row)
        return matched

    needle = demand_type.strip()
    short = needle[:-2] if needle.endswith("需求") else needle
    aliases = {needle, short, f"{short}需求"}

    matched = []
    for row in roots:
        labels: list[str] = []
        for key in ("需求类型", "demandType", "demandTypes", "demandNames", "demandName"):
            labels.extend(_as_str_list(row.get(key)))
        # demand 有时是带 name 的对象列表
        labels.extend(_as_str_list(row.get("demand")))
        if any(any(a in lab or lab in a for a in aliases) for lab in labels):
            matched.append(row)
    return matched


def root_word_of(row: dict[str, Any]) -> str:
    for key in ("rootWord", "root", "词根", "keyWord", "name"):
        val = row.get(key)
        if val:
            return str(val)
    return ""


def verify_dy_root_keywords(
    client: _DemandClient,
    *,
    cate_id: str,
    first_cate_id: str,
    date: str | int,
    dates_type: str | int,
    demand_type: str,
    demand_id: int | None = None,
    use_gpt: int = 0,
    use_ai: bool = False,
    max_roots: int = 5,
    platform: str = "DY",
) -> dict[str, Any]:
    """单类目验证：归类 → 本地筛需求类型 → 关键词。

    返回::
        {
          "root_payload": ...,
          "roots_all_count": int,
          "roots": [...],          # 筛选后（已截断 max_roots）
          "root_words": [...],
          "keywords": ...,
          "filter": {"demand_type": ..., "demand_id": ...},
        }
    """
    root_payload = client.root_key_list_by_dy(
        platform=platform,
        cate_id=cate_id,
        date=date,
        dates_type=dates_type,
        use_gpt=use_gpt,
        first_cate_id=first_cate_id,
    )
    all_roots = normalize_root_list(root_payload)
    filtered = filter_roots_by_demand(
        all_roots, demand_type=demand_type, demand_id=demand_id
    )
    # 若名称筛不到且未给 demand_id：保留空列表并让调用方看到样例字段（不偷偷改用全量，避免误报成功）
    limited = filtered[: max(0, max_roots)]
    words = [w for w in (root_word_of(r) for r in limited) if w]

    keywords: Any = []
    if words:
        keywords = client.get_dy_keyword_by_root(
            platform=platform,
            cate_id=cate_id,
            date=date,
            dates_type=dates_type,
            root_word_list=words,
            use_ai=use_ai,
        )

    sample_keys: list[str] = []
    if all_roots:
        sample_keys = sorted({k for k in all_roots[0].keys()})

    return {
        "root_payload_meta": {
            "type": type(root_payload).__name__,
            "roots_all_count": len(all_roots),
            "sample_field_names": sample_keys,
        },
        "filter": {
            "demand_type": demand_type,
            "demand_id": demand_id,
            "matched_count": len(filtered),
            "used_count": len(limited),
        },
        "roots": limited,
        "root_words": words,
        "keywords": keywords,
    }
