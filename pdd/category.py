# -*- coding: utf-8 -*-
"""拼多多类目映射：飞书里的**类目文本** → 拼多多 ``cat_id`` / ``cat_ids``。

为什么要本地映射
----------------
拼多多发布需要**末级类目数字 ID**（``cat_id``），但飞书「渠道类目」表里只有文本
（``一级类目`` / ``二级类目`` / ``三级类目`` / ``渠道类目``）。子账号又没有「店铺信息编辑」
权限（发布页直接 40010），类目树接口 ``/vodka/v2/mms/cat1List`` 还会因为调用频繁被
``54001`` 冷却，所以把「类目名 → ID」固化成仓库内的 JSON 更稳：

- 数据源 A：**在售商品列表**（``/vodka/v2/mms/query/display/mall/goodsList``）每条都带
  ``cat_id`` + ``cat_name``，本店 2000+ 商品能反推出大部分末级类目；
- 数据源 B：人工/主账号补齐（``cat_id=0`` 的那几条）。

文件结构
--------
``pdd/data/category_map.json``::

    {"version": 1, "categories": [
        {"编号": "00168", "record_id": "rec...", "一级": "...", "二级": "...",
         "三级": "奶粉储存盒/奶粉盒", "cat_id": 14883, "cat_ids": [14883]}, ...]}

``pdd/data/pdd_cat_name_ids.json``：原始反推结果（``cat_name → cat_id``），由
``refresh_name_ids_from_goods`` 生成，便于以后店里新增类目时增量刷新。

文本归一化
----------
飞书里同一个类目可能写成 ``A/B/...C``、``A／B``、``A>B>C`` 或带 ``_拼多多`` 后缀，
所以 ``normalize`` 统一：全角斜杠→半角、去空白、去 ``_拼多多`` 后缀、按 ``>`` 取末级。
"""

from __future__ import annotations

# json：读写映射文件。
import json

# re：拆分「>」层级与压缩空白。
import re

# datetime：写 refreshed_at，方便判断映射新旧。
from datetime import datetime

# pathlib：定位 pdd/data 目录。
from pathlib import Path

# typing：返回结构标注。
from typing import Any

__all__ = [
    "CATEGORY_MAP_PATH",
    "NAME_IDS_PATH",
    "CategoryMapError",
    "load_categories",
    "normalize",
    "resolve",
    "cat_ids_for",
    "set_cat_id",
    "refresh_name_ids_from_goods",
]

DATA_DIR = Path(__file__).resolve().parent / "data"
CATEGORY_MAP_PATH = DATA_DIR / "category_map.json"
NAME_IDS_PATH = DATA_DIR / "pdd_cat_name_ids.json"

_SUFFIX = re.compile(r"[_\-\s]*拼多多$")


class CategoryMapError(Exception):
    """映射文件缺失/损坏。"""


def normalize(text: Any) -> str:
    """把类目文本归一成「末级类目名」。

    - ``None`` → 空串；
    - 全角斜杠 ``／`` → ``/``；
    - 去掉 ``_拼多多`` 这类后缀；
    - 含 ``>`` 时取最后一级（飞书「完整类目」是 ``一级>二级>三级``）。
    """
    value = str(text or "").replace("＞", ">").replace("／", "/").strip()
    value = _SUFFIX.sub("", value)
    if ">" in value:
        parts = [p.strip() for p in value.split(">") if p.strip()]
        value = parts[-1] if parts else ""
    return re.sub(r"\s+", "", value)


def _load(path: Path = NAME_IDS_PATH) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CategoryMapError(f"读不了 {path}: {exc}") from exc


def load_categories(path: Path = CATEGORY_MAP_PATH) -> list[dict[str, Any]]:
    """读 ``categories`` 数组；文件不存在视为空表。"""
    data = _load(path) or {}
    categories = data.get("categories")
    return list(categories) if isinstance(categories, list) else []


def resolve(text: Any, *, path: Path = CATEGORY_MAP_PATH) -> dict[str, Any] | None:
    """类目文本 → 映射条目（含 ``cat_id`` / ``cat_ids``）；找不到返回 ``None``。

    匹配顺序（都用 :func:`normalize` 归一后比较）：
    1. 与 ``三级`` 完全一致；
    2. 与 ``渠道类目`` 完全一致；
    3. 其余候选（一级/二级 文本）完全一致；
    4. 名称互相包含且唯一命中（例如飞书写「奶粉袋」而表里是「奶粉储存盒/奶粉盒」不会命中，
       这条只兜住「多写了后缀」这类差异）。
    """
    wanted = normalize(text)
    if not wanted:
        return None
    categories = load_categories(path)
    for key in ("三级", "渠道类目"):
        for item in categories:
            if normalize(item.get(key)) == wanted:
                return item
    # 一级/二级 只能「唯一命中」才认：否则「待产用品」这种二级名会把一批商品带到同一条映射上。
    for key in ("一级", "二级"):
        hits = [item for item in categories if normalize(item.get(key)) == wanted]
        if len(hits) == 1:
            return hits[0]
    # 最后兜住「多写/少写几个字」：如飞书写「奶粉盒」，映射里是「奶粉储存盒/奶粉盒」。
    fuzzy = [
        item
        for item in categories
        if normalize(item.get("三级")) and (
            wanted in normalize(item.get("三级")) or normalize(item.get("三级")) in wanted
        )
    ]
    return fuzzy[0] if len(fuzzy) == 1 else None


def cat_ids_for(text: Any, *, path: Path = CATEGORY_MAP_PATH) -> list[int]:
    """类目文本 → ``cat_ids``；没配到或还没填 ID 时返回空列表。"""
    item = resolve(text, path=path)
    if not item:
        return []
    ids = [int(x) for x in (item.get("cat_ids") or []) if str(x).isdigit() and int(x) > 0]
    if ids:
        return ids
    cat_id = int(item.get("cat_id") or 0)
    return [cat_id] if cat_id > 0 else []


def set_cat_id(
    text: Any,
    cat_id: int,
    *,
    cat_ids: list[int] | None = None,
    path: Path = CATEGORY_MAP_PATH,
) -> bool:
    """给某个类目补上 ``cat_id``（同时写 ``cat_ids``）并落盘；命中返回 True。

    注意：``resolve`` 每次都会重新读文件，所以这里必须**改落盘前的同一份数据**，
    改 ``resolve`` 返回的临时 dict 不会写进文件（踩过）。
    """
    wanted = normalize(text)
    if not wanted:
        return False
    data = _load(path) or {"version": 1, "categories": []}
    categories = data.get("categories") or []
    target = None
    for key in ("三级", "渠道类目", "二级", "一级"):
        target = next((c for c in categories if normalize(c.get(key)) == wanted), None)
        if target:
            break
    if target is None:
        return False
    target["cat_id"] = int(cat_id)
    target["cat_ids"] = [int(x) for x in (cat_ids or ([int(cat_id)] if cat_id else []))]
    data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def refresh_name_ids_from_goods(
    *,
    account: str | None = None,
    page_size: int = 100,
    max_pages: int = 60,
) -> dict[str, int]:
    """翻在售商品列表，刷新 ``cat_name → cat_id``，并把交集写回 ``category_map.json``。

    只读操作（``goodsList`` 需要一个 anti-content，内部从浏览器现采）。
    返回最新的 ``{类目名: cat_id}``；同时会更新两个 JSON 文件。
    """
    from pdd import goods_admin as ga
    from pdd.anti_content import capture_via_cdp
    from pdd.client import PddClient

    client = PddClient(account=account)
    client.load_session()
    captured = capture_via_cdp()
    client.set_anti_content(getattr(captured, "value", captured))

    mapping: dict[str, int] = {}
    samples: dict[str, dict[str, Any]] = {}
    page_no = 1
    while page_no <= max_pages:
        page = ga.list_goods(client, page=page_no, size=page_size)
        if not page.items:
            break
        for item in page.items:
            if item.cat_id and item.cat_name:
                mapping.setdefault(item.cat_name, item.cat_id)
                samples.setdefault(item.cat_name, {"goods_id": item.goods_id})
        page_no += 1

    payload = {
        "version": 1,
        "source": "pdd goods list (cat_id + cat_name)",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cat_name_to_id": dict(sorted(mapping.items())),
        "samples": samples,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    NAME_IDS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    categories = load_categories()
    changed = 0
    for item in categories:
        if item.get("cat_id"):
            continue
        hit = mapping.get(normalize(item.get("三级")))
        if hit:
            item["cat_id"] = int(hit)
            item["cat_ids"] = [int(hit)]
            changed += 1
    if categories:
        CATEGORY_MAP_PATH.write_text(
            json.dumps(
                {
                    "version": 1,
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "categories": categories,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return mapping
