"""demand 词根接口单测：mock biplugs，不打外网。"""

from __future__ import annotations

import json

import responses

from bianjie.client import BianjieClient
from bianjie.crypto import encrypt_password
from bianjie.demand import DemandApiError


PLUGS = "https://biplugs.ecbis.cn/prod"


def _client() -> BianjieClient:
    return BianjieClient(plugs_base=PLUGS)


@responses.activate
def test_root_key_list_get_decrypts():
    plain = {"keyWordVoList": [{"rootWord": "防晒"}], "useAi": False}
    cipher = encrypt_password(json.dumps(plain, ensure_ascii=False))
    responses.add(
        responses.GET,
        f"{PLUGS}/demand/rootKeyList",
        json={"success": True, "code": 0, "content": None, "data": cipher, "trace": "t1"},
        status=200,
    )
    data = _client().root_key_list(
        platform="TX",
        cate_id="50008163",
        date="202410",
        dates_type="month",
        use_gpt=0,
        first_cate_id="50008163",
    )
    assert data["keyWordVoList"][0]["rootWord"] == "防晒"
    req = responses.calls[0].request
    assert req.params["platform"] == "TX"
    assert req.params["cateId"] == "50008163"
    assert req.params["useGpt"] == "0"


@responses.activate
def test_get_keyword_by_root_posts_json():
    plain = {"hotWordList": [{"keyWord": "防晒霜"}]}
    cipher = encrypt_password(json.dumps(plain, ensure_ascii=False))
    responses.add(
        responses.POST,
        f"{PLUGS}/demand/getKeyWordByRoot",
        json={"success": True, "code": 0, "data": cipher, "trace": "t2"},
        status=200,
    )
    data = _client().get_keyword_by_root(
        platform="TX",
        cate_id="50008163",
        date="202410",
        dates_type="month",
        root_word_list=["防晒"],
        use_ai=False,
    )
    assert data["hotWordList"][0]["keyWord"] == "防晒霜"
    req = responses.calls[0].request
    assert "application/json" in req.headers["Content-Type"]
    body = json.loads(req.body)
    assert body["rootWordList"] == ["防晒"]
    assert body["useAi"] is False


@responses.activate
def test_get_goods_info_by_root_joins_root_list():
    plain = {"columnData": []}
    cipher = encrypt_password(json.dumps(plain, ensure_ascii=False))
    responses.add(
        responses.GET,
        f"{PLUGS}/demand/getGoodsInfoByRoot",
        json={"success": True, "code": 0, "data": cipher},
        status=200,
    )
    _client().get_goods_info_by_root(
        platform="TX",
        cate_id="1",
        month="2024-10",
        dates_type="month",
        root_word_list=["a", "b"],
    )
    assert responses.calls[0].request.params["rootWordList"] == "a,b"
    assert responses.calls[0].request.params["month"] == "2024-10"


@responses.activate
def test_demand_business_error_raises():
    responses.add(
        responses.GET,
        f"{PLUGS}/demand/rootKeyListByDy",
        json={
            "success": False,
            "code": 100013,
            "content": "当前账号已被禁用访问市场数据",
            "data": None,
            "trace": "x",
        },
        status=200,
    )
    try:
        _client().root_key_list_by_dy(
            platform="DY",
            cate_id="1",
            date="202410",
            dates_type="month",
            use_gpt=0,
            first_cate_id="1",
        )
        assert False, "expected DemandApiError"
    except DemandApiError as exc:
        assert exc.code == 100013
        assert "市场数据权限" in str(exc)


@responses.activate
def test_root_key_list_auto_picks_dy_path():
    plain = {"keyWordVoList": []}
    cipher = encrypt_password(json.dumps(plain, ensure_ascii=False))
    responses.add(
        responses.GET,
        f"{PLUGS}/demand/rootKeyListByDy",
        json={"success": True, "code": 0, "data": cipher},
        status=200,
    )
    _client().root_key_list_auto(
        platform="DY",
        cate_id="1",
        date="202410",
        dates_type="month",
        use_gpt=0,
        first_cate_id="1",
    )
    assert "/demand/rootKeyListByDy" in responses.calls[0].request.url


@responses.activate
def test_get_dy_goods_list_by_keyword_json():
    plain = {"columnData": []}
    cipher = encrypt_password(json.dumps(plain, ensure_ascii=False))
    responses.add(
        responses.POST,
        f"{PLUGS}/demand/getDyGoodsListByKeyWord",
        json={"success": True, "code": 0, "data": cipher},
        status=200,
    )
    _client().get_dy_goods_list_by_keyword(
        cate_id="1",
        start_date="202410",
        end_date="202410",
        days_type="month",
        key_word=["防晒", "隔离"],
        platform="DY",
    )
    body = json.loads(responses.calls[0].request.body)
    assert body["keyWord"] == "防晒,隔离"
    assert body["platform"] == "DY"
