"""多 SKU 规格（pdd.spec）：规格名匹配、组合展开、业务表字段解析。

规格名列表来自 ``/glide/v2/mms/query/spec/name/list``（真机实测 cat_id=15396
返回 34 个规格名）；规格值允许商家自定义（``spec_id=0, is_custom=1``）。
"""

from __future__ import annotations

import pytest

from pdd import spec as S


class FakeClient:
    def __init__(self, result=None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._result = result if result is not None else []

    def api_post(self, path: str, *, json_body=None, **kwargs):  # noqa: ANN001
        self.calls.append((path, json_body or {}))
        return {"success": True, "error_code": 1000000, "result": self._result}


NAMES = [
    S.SpecName(id=1218, name="款式", is_recommended=True),
    S.SpecName(id=1216, name="尺寸"),
    S.SpecName(id=1473, name="型号"),
]


def test_list_spec_names_parses_value_and_label():
    fake = FakeClient(
        [
            {"id": 1218, "value": "款式", "is_recommended": True},
            {"id": 1216, "label": "尺寸", "is_recommended": False},
        ]
    )
    names = S.list_spec_names(fake, 15396)
    assert [n.name for n in names] == ["款式", "尺寸"]
    assert names[0].is_recommended is True
    assert fake.calls[0] == (S.SPEC_NAME_PATH, {"cat_id": 15396})


def test_list_spec_names_handles_non_list_result():
    assert S.list_spec_names(FakeClient(result=None), 1) == []


def test_match_spec_name_exact_then_contains_then_alias():
    assert S.match_spec_name(NAMES, "尺寸").id == 1216          # 精确
    assert S.match_spec_name(NAMES, "型").name == "型号"        # 包含
    assert S.match_spec_name(NAMES, "尺码").id == 1216           # 近义词表
    assert S.match_spec_name(NAMES, "火星规格").name == "款式"    # 退回推荐项
    assert S.match_spec_name(NAMES, "") is None


def test_register_spec_group_returns_int_and_swallows_errors():
    fake = FakeClient(result=1337)
    assert S.register_spec_group(fake, cat_id=15396, parent_id=1218, name="款式") == 1337

    class Boom(FakeClient):
        def api_post(self, path, *, json_body=None, **kw):  # noqa: ANN001
            raise RuntimeError("boom")

    assert S.register_spec_group(Boom(), cat_id=1, parent_id=1, name="x") is None


def test_build_spec_combinations_cartesian():
    combos = S.build_spec_combinations(
        [
            (S.SpecName(id=1218, name="款式"), ["A款", "B款"]),
            (S.SpecName(id=1216, name="尺寸"), ["M", "L"]),
        ]
    )
    assert len(combos) == 4
    first = combos[0]
    assert [v.spec_name for v in first] == ["A款", "M"]
    assert all(v.is_custom == 1 and v.spec_id == 0 for v in first)
    # 转成接口结构后字段名必须与抓包一致
    payload = first[0].to_dict()
    assert set(payload) == {"parent_id", "parent_name", "spec_id", "spec_name", "is_custom"}


def test_build_spec_combinations_requires_values():
    with pytest.raises(ValueError):
        S.build_spec_combinations([(S.SpecName(id=1, name="款式"), [])])
    with pytest.raises(ValueError):
        S.build_spec_combinations([])


def test_parse_spec_selections_doudian_style():
    task = {
        "规格参数1-名称": "尺寸",
        "规格参数1-选择": "S,M，L、XL",
        "规格参数2-名称": "款式",
        "规格参数2-选择": ["A款", "B款"],
    }
    pairs = S.parse_spec_selections(task, NAMES)
    assert len(pairs) == 2
    assert pairs[0][0].id == 1216
    assert pairs[0][1] == ["S", "M", "L", "XL"]
    assert pairs[1][0].id == 1218
    assert pairs[1][1] == ["A款", "B款"]


def test_parse_spec_selections_array_style():
    task = {"specs": [{"名称": "尺码", "选择": "M,L"}]}
    pairs = S.parse_spec_selections(task, NAMES)
    assert pairs[0][0].id == 1216   # 尺码 → 尺寸
    assert pairs[0][1] == ["M", "L"]


def test_parse_spec_selections_empty_when_nothing_matched():
    assert S.parse_spec_selections({}, NAMES) == []


def test_parse_spec_selections_skips_group_without_values():
    task = {"规格参数1-名称": "尺寸", "规格参数1-选择": ""}
    assert S.parse_spec_selections(task, NAMES) == []
