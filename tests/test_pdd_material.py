"""素材中心（pdd.material）：类型枚举、列表拍平、短标题写入（fake client）。

素材位编号与审核状态来自商品编辑页 JS 的权威枚举：

    MATERIAL_TYPE:          WHITE=1 MAIN=2 LONG=3 TITLE=4 SCENE=5 MODEL=6 TRANSPARENT=7
    MATERIAL_CHECK_STATUS:  AUDITING=1 PASSED=2 REJECTED=3 ...

短标题（TITLE=4）就是 ``commit/submit`` 报 1000132 时读的那条记录，
所以这里重点覆盖它的写入与长度校验。
"""

from __future__ import annotations

import pytest

from pdd import material as M


class FakeClient:
    def __init__(self, response: dict | None = None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._response = response or {"success": True, "error_code": 1000000, "result": 1}

    def api_post(self, path: str, *, json_body=None, **kwargs):  # noqa: ANN001
        self.calls.append((path, json_body or {}))
        return self._response


def test_material_type_enum_matches_frontend():
    assert M.MATERIAL_TYPE_NAMES == {
        1: "白底图",
        2: "主图",
        3: "长图",
        4: "短标题",
        5: "场景图",
        6: "模特白底图",
        7: "透明图",
    }
    assert M.SHORT_TITLE_TYPE == 4
    assert M.MATERIAL_TYPE_NAMES[M.SHORT_TITLE_TYPE] == "短标题"


def test_check_status_names():
    assert M.MATERIAL_CHECK_STATUS_NAMES[1] == "审核中"
    assert M.MATERIAL_CHECK_STATUS_NAMES[2] == "审核通过"
    assert M.MATERIAL_CHECK_STATUS_NAMES[3] == "审核驳回"


def test_query_materials_flattens_material_vos():
    fake = FakeClient(
        {
            "success": True,
            "result": {
                "total": 2047,
                "material_vos": [
                    {
                        "goods_search_info_vo": {"goods_id": 1001},
                        "material_check_vos": {
                            "1": {"id": 11, "type": 1, "type_name": "白底图", "check_status": 2,
                                  "content": "https://img/a.jpeg", "online_material": "https://img/a.jpeg"},
                            "4": {"id": 14, "type": 4, "type_name": "短标题", "check_status": 1,
                                  "content": "孕妇产妇专用卫生巾"},
                        },
                    }
                ],
            },
        }
    )
    total, items = M.query_materials(fake, page=1, page_size=10)
    assert total == 2047
    assert len(items) == 2
    by_type = {i.type_: i for i in items}
    assert by_type[1].type_name == "白底图"
    assert by_type[4].is_short_title is True
    assert by_type[4].content == "孕妇产妇专用卫生巾"
    assert by_type[1].online_material.startswith("https://")


def test_query_materials_defaults_type_list():
    fake = FakeClient({"success": True, "result": {"total": 0, "material_vos": []}})
    M.query_materials(fake)
    _, body = fake.calls[0]
    assert body["type_list"] == [1, 3, 4, 5, 7, 6]
    assert body["order_by"] == "id:desc"


def test_upload_material_body_uses_source_4():
    fake = FakeClient({"success": True, "result": 56836121104})
    out = M.upload_material(fake, 1001, type_=M.SHORT_TITLE_TYPE, content="八个字符的短标题")
    assert out["result"] == 56836121104
    path, body = fake.calls[0]
    assert path == M.MATERIAL_CREATE_PATH
    # source=4 是「商品素材页人工上传」，前端固定传这个值，不能改
    assert body == {
        "goods_id": 1001,
        "type": 4,
        "content": "八个字符的短标题",
        "source": 4,
    }


def test_set_short_title_rejects_bad_length():
    fake = FakeClient()
    with pytest.raises(M.MaterialError):
        M.set_short_title(fake, 1, "太短")
    with pytest.raises(M.MaterialError):
        M.set_short_title(fake, 1, "超" * 21)
    assert fake.calls == []


def test_set_short_title_accepts_boundary_lengths():
    fake = FakeClient()
    M.set_short_title(fake, 1, "八" * 8)
    M.set_short_title(fake, 1, "二" * 20)
    assert len(fake.calls) == 2
    assert all(c[1]["type"] == M.SHORT_TITLE_TYPE for c in fake.calls)


def test_delete_material_body():
    fake = FakeClient()
    M.delete_material(fake, 12345)
    path, body = fake.calls[0]
    assert path == M.MATERIAL_DELETE_PATH
    assert body == {"id": 12345}


def test_get_goods_material_empty_result_is_not_error():
    """接口对无素材商品返回 result=null，这里必须当「没有」而不是异常。"""
    fake = FakeClient({"success": True, "error_code": 1000000, "result": None})
    got = M.get_goods_material(fake, 1)
    assert got.has_material is False
    assert got.is_online is False
