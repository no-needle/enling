# -*- coding: utf-8 -*-
"""类目映射单测：文本归一、文本 → cat_id 解析、回填与飞书字段兜底。

只用临时 JSON + 虚构 ID，不联网、不依赖店铺真实数据；最后一条用仓库里的真实映射
做一次「这条链路确实能解析」的冒烟检查。
"""

import json

import pytest

from pdd import category
from pdd.publish import auto


@pytest.fixture
def mapfile(tmp_path):
    payload = {
        "version": 1,
        "categories": [
            {"编号": "00168", "record_id": "rec-a", "一级": "婴童用品",
             "二级": "水杯/餐具/研磨/附件", "三级": "奶粉储存盒/奶粉盒",
             "cat_id": 14883, "cat_ids": [14883]},
            {"编号": "00145", "record_id": "rec-b", "一级": "婴童尿裤",
             "二级": "布尿裤/尿垫", "三级": "隔尿床垫", "cat_id": 19302, "cat_ids": [19302]},
            {"编号": "00999", "record_id": "rec-c", "一级": "婴童用品",
             "二级": "待补类目", "三级": "还没ID的类目", "cat_id": 0, "cat_ids": []},
        ],
    }
    path = tmp_path / "category_map.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("raw,expected", [
    ("奶粉储存盒/奶粉盒", "奶粉储存盒/奶粉盒"),
    ("婴童用品>水杯/餐具/研磨/附件>奶粉储存盒/奶粉盒", "奶粉储存盒/奶粉盒"),
    ("奶粉储存盒／奶粉盒", "奶粉储存盒/奶粉盒"),
    ("哺乳衣月子服_拼多多", "哺乳衣月子服"),
    ("  带 空格 的 ", "带空格的"),
    (None, ""),
])
def test_normalize(raw, expected):
    assert category.normalize(raw) == expected


def test_resolve_by_leaf_and_channel_text(mapfile):
    assert category.resolve("奶粉储存盒/奶粉盒", path=mapfile)["cat_id"] == 14883
    # 完整类目文本取末级
    assert category.resolve("婴童用品>水杯/餐具/研磨/附件>奶粉储存盒/奶粉盒", path=mapfile)["编号"] == "00168"
    assert category.cat_ids_for("隔尿床垫", path=mapfile) == [19302]


def test_ambiguous_level2_is_not_used(mapfile):
    """二级类目名只有在唯一命中时才认，避免一批商品被带到同一条映射。"""
    payload = json.loads(mapfile.read_text(encoding="utf-8"))
    payload["categories"].append(
        {"编号": "00200", "record_id": "rec-d", "一级": "婴童用品", "二级": "水杯/餐具/研磨/附件",
         "三级": "食饭兜", "cat_id": 25002, "cat_ids": [25002]}
    )
    mapfile.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    # 「水杯/餐具/研磨/附件」命中两条 → 不算唯一，return None（而不是随便挑一条）
    assert category.resolve("水杯/餐具/研磨/附件", path=mapfile) is None
    # 三级名仍然精确命中
    assert category.cat_ids_for("食饭兜", path=mapfile) == [25002]


def test_short_leaf_text_falls_back_to_fuzzy(mapfile):
    """飞书里常见的「少写几个字」：奶粉盒 → 奶粉储存盒/奶粉盒。"""
    assert category.cat_ids_for("奶粉盒", path=mapfile) == [14883]


def test_resolve_missing_and_unfilled(mapfile):
    assert category.resolve("根本不存在的类目", path=mapfile) is None
    # 命中但还没填 cat_id → cat_ids 为空列表（调用方要报可操作的错）
    assert category.resolve("还没ID的类目", path=mapfile)["cat_id"] == 0
    assert category.cat_ids_for("还没ID的类目", path=mapfile) == []


def test_set_cat_id_writes_back(mapfile):
    assert category.set_cat_id("还没ID的类目", 25001, path=mapfile) is True
    assert category.cat_ids_for("还没ID的类目", path=mapfile) == [25001]
    data = json.loads(mapfile.read_text(encoding="utf-8"))
    item = next(c for c in data["categories"] if c["三级"] == "还没ID的类目")
    assert item["cat_ids"] == [25001]
    assert category.set_cat_id("不存在", 1, path=mapfile) is False


def test_auto_fields_fall_back_to_map(monkeypatch):
    """飞书没给「类目ID」时，用完整类目文本去本地映射取 cat_ids。"""
    monkeypatch.setattr(
        "pdd.category.cat_ids_for",
        lambda text: [14883] if category.normalize(text) == "奶粉储存盒/奶粉盒" else [],
    )
    assert auto._category_ids_from_map({"完整类目": [{"text": "婴童用品>水杯/餐具/研磨/附件>奶粉储存盒/奶粉盒"}]}) == [14883]
    assert auto._category_ids_from_map({"完整类目": "不存在的类目"}) == []


def test_repo_map_smoke():
    """仓库自带的映射至少能解析出「奶粉储存盒/奶粉盒」，且 cat_ids 与 cat_id 一致。"""
    ids = category.cat_ids_for("婴童用品>水杯/餐具/研磨/附件>奶粉储存盒/奶粉盒")
    assert ids and all(isinstance(x, int) and x > 0 for x in ids)
    item = category.resolve("奶粉储存盒/奶粉盒")
    assert item["cat_id"] == ids[0]
