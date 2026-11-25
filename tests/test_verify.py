"""单条词根验证：本地需求类型筛选与编排（mock client）。"""

from __future__ import annotations

from bianjie.verify import (
    filter_roots_by_demand,
    group_roots_by_demand,
    normalize_root_list,
    verify_dy_root_keywords,
)


def test_normalize_root_list_from_key_word_vo_list():
    raw = {"keyWordVoList": [{"rootWord": "a", "demand": [1]}], "useAi": False}
    assert normalize_root_list(raw)[0]["rootWord"] == "a"


def test_group_roots_by_demand():
    raw = {
        "keyWordVoList": [
            {"rootWord": "牙胶", "demand": [0]},
            {"rootWord": "婴儿", "demand": [1]},
            {"rootWord": "专用", "demand": [3]},
            {"rootWord": "世喜", "demand": [5]},
            {"rootWord": "口欲期", "demand": [8]},
        ]
    }
    grouped = group_roots_by_demand(raw)
    assert grouped["品类需求"] == {"demand_id": 0, "rootWord": ["牙胶"]}
    assert grouped["人群需求"]["rootWord"] == ["婴儿"]
    assert grouped["功能需求"]["demand_id"] == 3
    assert grouped["品牌需求"]["rootWord"] == ["世喜"]
    assert grouped["其他需求"]["rootWord"] == ["口欲期"]


def test_filter_roots_by_demand_id():
    roots = [
        {"rootWord": "防晒", "demand": [1, 3]},
        {"rootWord": "隔离", "demand": [2]},
    ]
    out = filter_roots_by_demand(roots, demand_type="定制需求", demand_id=3)
    assert [r["rootWord"] for r in out] == ["防晒"]


def test_filter_roots_by_demand_type_name_field():
    roots = [
        {"rootWord": "a", "需求类型": ["品牌需求", "定制需求"]},
        {"rootWord": "b", "需求类型": ["品类需求"]},
    ]
    out = filter_roots_by_demand(roots, demand_type="定制需求")
    assert [r["rootWord"] for r in out] == ["a"]


def test_verify_dy_root_keywords_calls_keyword_api():
    class FakeClient:
        def __init__(self):
            self.kw_args = None

        def root_key_list_by_dy(self, **kwargs):
            return {
                "keyWordVoList": [
                    {"rootWord": "词1", "demand": [9], "需求类型": ["定制需求"]},
                    {"rootWord": "词2", "demand": [1], "需求类型": ["品牌需求"]},
                ]
            }

        def get_dy_keyword_by_root(self, **kwargs):
            self.kw_args = kwargs
            return [{"keyWord": "词1相关"}]

    client = FakeClient()
    result = verify_dy_root_keywords(
        client,
        cate_id="100",
        first_cate_id="100",
        date="20241101",
        dates_type="week",
        demand_type="定制需求",
        max_roots=5,
    )
    assert [r["rootWord"] for r in result["roots"]] == ["词1"]
    assert client.kw_args["root_word_list"] == ["词1"]
    assert result["keywords"][0]["keyWord"] == "词1相关"
