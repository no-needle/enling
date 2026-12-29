# -*- coding: utf-8 -*-
"""类目规格（多 SKU 的 ``skus[].spec``）：规格名列表 + 组合生成。

本文件职责
----------
给「一个商品挂多个 SKU」提供数据来源。拼多多的多 SKU 要求 ``skus[].spec`` 是
对象数组，每个元素形如::

    {"parent_id": 1218, "parent_name": "款式",
     "spec_id": 182307, "spec_name": "款式A", "is_custom": 0}

其中 ``parent_id`` / `spec_id` **不能自己编**，必须来自类目的规格模板。

接口（2026-12-02 真机确认）
--------------------------
| 用途 | 接口 | 请求体 | 响应 |
|------|------|--------|------|
| 规格名列表 | ``POST /glide/v2/mms/query/spec/name/list`` | ``{cat_id}`` | ``[{id, value, label, is_recommended}]`` |
| 规格组登记 | ``POST /glide/v2/mms/query/spec/by/name`` | ``{parent_id, name, cat_id}`` | ``result: <规格组 id 整数>`` |

实测：``cat_id=15396``（湿巾）返回 34 个规格名（款式 1218 / 组合 2774 / 尺寸 1216 /
型号 1473 …）；``by/name`` 对同一 ``(parent_id, name)`` 幂等返回固定整数
（款式→1337、尺寸→943）。

``by/name`` 返回的那个整数**不是** ``SpecItem.parent_id``：
抓包里的 ``parent_id`` 就是 ``spec/name/list`` 的 ``id``（1218），
所以本模块把 ``by/name`` 只当「确认该规格组在当前类目可用」的登记动作。

自定义规格值
------------
拼多多允许商家自定义规格值（前端 ``spec_id: 0, is_custom: 1``）。
所以没有「规格值列表」接口也能做多 SKU：规格名取自类目模板，
值用业务表里的文案即可。

标准库 / 第三方依赖
------------------
- ``dataclasses``：规格名与选择结果做成值对象。
- ``itertools``：把「每个规格的候选值」展开成笛卡尔积（多 SKU 组合）。
- 网络走 ``pdd.client.PddClient``。
"""

from __future__ import annotations

# dataclass：规格名 / 单个规格值 / 生成结果都用结构化对象，避免裸 dict。
from dataclasses import dataclass, field

# itertools：product 生成多规格组合（款式×尺寸 = 4 个 SKU 这种）。
from itertools import product

# typing：类型标注。
from typing import Any, Iterable, Sequence

from .client import PddClient

__all__ = [
    "SPEC_NAME_PATH",
    "SPEC_BY_NAME_PATH",
    "SpecName",
    "SpecValue",
    "list_spec_names",
    "match_spec_name",
    "register_spec_group",
    "build_spec_combinations",
    "parse_spec_selections",
]

SPEC_NAME_PATH = "/glide/v2/mms/query/spec/name/list"
SPEC_BY_NAME_PATH = "/glide/v2/mms/query/spec/by/name"

# 自定义规格值的 is_custom / spec_id 约定（对齐前端 vk() 函数）
CUSTOM_SPEC_ID = 0
IS_CUSTOM = 1


@dataclass(frozen=True)
class SpecName:
    """类目下可用的一条规格名（如「尺寸」「款式」）。"""

    id: int
    name: str
    is_recommended: bool = False

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> "SpecName":
        return cls(
            id=int(raw.get("id") or 0),
            # 接口两种形态都出现过：value / label 取有值的那个
            name=str(raw.get("value") or raw.get("label") or ""),
            is_recommended=bool(raw.get("is_recommended")),
        )


@dataclass(frozen=True)
class SpecValue:
    """一个规格值；``spec_id=0`` + ``is_custom=1`` 表示商家自定义。"""

    parent_id: int
    parent_name: str
    spec_name: str
    spec_id: int = CUSTOM_SPEC_ID
    is_custom: int = IS_CUSTOM

    def to_dict(self) -> dict[str, Any]:
        """转成 ``skus[].spec[]`` 里的元素结构（与抓包逐字段对齐）。"""
        return {
            "parent_id": int(self.parent_id),
            "parent_name": str(self.parent_name),
            "spec_id": int(self.spec_id),
            "spec_name": str(self.spec_name),
            "is_custom": int(self.is_custom),
        }


def list_spec_names(client: PddClient, cat_id: int) -> list[SpecName]:
    """拉某个类目可用的规格名（不含 anti-content，glide 系列）。"""
    data = client.api_post(SPEC_NAME_PATH, json_body={"cat_id": int(cat_id)})
    raw = data.get("result") or []
    if not isinstance(raw, list):
        return []
    return [SpecName.from_api(item) for item in raw if isinstance(item, dict)]


def match_spec_name(names: Sequence[SpecName], keyword: str) -> SpecName | None:
    """按中文名匹配规格名：先精确、再包含、最后「推荐项」。

    业务表里的写法五花八门（「规格参数1-名称」= 尺寸 / 尺码 / 大小），
    所以给三层兜底；还匹配不到就返回 None，由调用方决定是否跳过。
    """
    text = (keyword or "").strip()
    if not text:
        return None
    for item in names:
        if item.name == text:
            return item
    for item in names:
        if text in item.name or item.name in text:
            return item
    # 「尺码」与「尺寸」这类近义词，只做一个最小映射，不搞模糊猜测
    alias = {"尺码": "尺寸", "大小": "尺寸", "颜色分类": "颜色", "规格": "款式"}
    target = alias.get(text)
    if target:
        for item in names:
            if item.name == target:
                return item
    for item in names:
        if item.is_recommended:
            return item
    return None


def register_spec_group(
    client: PddClient,
    *,
    cat_id: int,
    parent_id: int,
    name: str,
) -> int | None:
    """向类目登记/查询一个**规格值**，返回它的 ``spec_id``。

    **参数语义（2026-12-05 用真实抓包核对过，之前这里写反了）**

    - ``parent_id``：规格组 id，来自 ``spec/name/list``（「款式」= 1218）；
    - ``name``：**规格值**，不是规格组名（「洗护瓶」「双层加厚【30片】100ML」）；
    - ``cat_id``：商品的三级类目 id。

    返回的 ``result`` 就是 ``skus[].spec[].spec_id`` 该填的值。实测对照：

    .. code-block:: text

        {"parent_id":1218, "name":"双层加厚【30片】100ML+1支记号笔", "cat_id":15381}
        -> result: 31514941540     与商家后台保存请求里的 spec_id 完全一致
        {"parent_id":1218, "name":"洗护瓶", "cat_id":15394}
        -> result: 6104073234      新值第一次调用就会分配 id，且幂等

    这也解释了「13000005 规格的规格类型信息不一致」：之前拿**规格组名**去登记、
    再拿 ``spec_id=0 + is_custom=1`` 去保存，平台认为这个规格值没登记过。
    必须先用本函数拿到真实 ``spec_id``（``is_custom=0``）再提交。

    失败返回 None，调用方退回自定义值（``spec_id=0 + is_custom=1``）。
    """
    try:
        data = client.api_post(
            SPEC_BY_NAME_PATH,
            json_body={"parent_id": int(parent_id), "name": str(name), "cat_id": int(cat_id)},
        )
    except Exception:  # noqa: BLE001 — 登记失败不影响本地拼 spec
        return None
    result = data.get("result")
    return int(result) if isinstance(result, int) else None


def build_spec_combinations(
    selections: Sequence[tuple[SpecName, Sequence[str]]],
    *,
    value_ids: dict[tuple[int, str], int] | None = None,
) -> list[list[SpecValue]]:
    """把「规格名 + 候选值」展开成多 SKU 组合（笛卡尔积）。

    例：款式=[A,B]、尺寸=[M,L] → 4 个组合，每个组合是一个 ``SpecValue`` 列表，
    正好对应一条 ``skus[]`` 的 ``spec`` 字段。

    :param value_ids: ``{(规格组 parent_id, 规格值名): spec_id}``。
        **要传**才能生成平台接受的 spec —— ``spec_id=0 + is_custom=1`` 会被
        平台判成「规格类型信息不一致」（13000005）。用
        :func:`register_spec_group` 逐个值查回来填这里。

    失败情形：任何一个规格没有候选值就抛 ``ValueError``——宁可早报错，
    也不要生成一堆 spec 为空的 SKU（服务端会回 4000000）。
    """
    if not selections:
        raise ValueError("selections 不能为空")
    ids = value_ids or {}
    pools: list[list[SpecValue]] = []
    for spec_name, values in selections:
        cleaned = [str(v).strip() for v in values if str(v or "").strip()]
        if not cleaned:
            raise ValueError(f"规格「{spec_name.name}」没有候选值")
        pool: list[SpecValue] = []
        for value in cleaned:
            spec_id = int(ids.get((spec_name.id, value)) or CUSTOM_SPEC_ID)
            pool.append(
                SpecValue(
                    parent_id=spec_name.id,
                    parent_name=spec_name.name,
                    spec_name=value,
                    spec_id=spec_id,
                    # 查到真实 id 就是平台登记的「标准值」；查不到才退回自定义值。
                    is_custom=0 if spec_id else IS_CUSTOM,
                )
            )
        pools.append(pool)
    return [list(combo) for combo in product(*pools)]


def parse_spec_selections(
    task: dict[str, Any],
    names: Sequence[SpecName],
    *,
    max_groups: int = 3,
) -> list[tuple[SpecName, list[str]]]:
    """从业务表字段解析「规格名 → 候选值」。

    兼容两种写法（都是仓库里已有的表结构）：

    1. 抖店风格：``规格参数1-名称`` / ``规格参数1-选择``（选择里用 ``,``/``、`` 分隔）
    2. 数组风格：``specs: [{"名称": "尺寸", "选择": ["S","M"]}, ...]``

    解析不到任何一组就返回空列表（调用方据此保持单 SKU）。
    """
    raw_specs = task.get("specs")
    pairs: list[tuple[str, list[str]]] = []
    if isinstance(raw_specs, list) and raw_specs:
        for item in raw_specs:
            if not isinstance(item, dict):
                continue
            name = str(item.get("名称") or item.get("name") or "").strip()
            values = item.get("选择") or item.get("values") or item.get("value") or []
            if isinstance(values, str):
                values = [v for v in values.replace("，", ",").replace("、", ",").split(",")]
            pairs.append((name, [str(v).strip() for v in values if str(v).strip()]))
    else:
        for index in range(1, max_groups + 1):
            name = str(task.get(f"规格参数{index}-名称") or "").strip()
            raw_values = task.get(f"规格参数{index}-选择")
            if not name or not raw_values:
                continue
            if isinstance(raw_values, str):
                text = raw_values.replace("，", ",").replace("、", ",")
                values = [v.strip() for v in text.split(",") if v.strip()]
            else:
                values = [str(v).strip() for v in raw_values if str(v).strip()]
            if values:
                pairs.append((name, values))

    out: list[tuple[SpecName, list[str]]] = []
    for name, values in pairs:
        matched = match_spec_name(names, name)
        if matched is None:
            # 匹配不到就用「第一推荐项」兜底，但保留业务表里的名字作 parent_name，
            # 这样后台看到的还是业务语义（尺寸/款式），不是平台的默认名。
            fallback = next((n for n in names if n.is_recommended), None)
            if fallback is None:
                continue
            matched = fallback
        out.append((matched, values))
    return out
