"""类目名称 → ID 解析单测（responses mock）。"""

from __future__ import annotations

import json

import pytest
import responses

from doudian.publish.category import (
    _names_match,
    resolve_category_by_names,
)
from doudian.client import DoudianClient
from doudian.publish.product import ProductApiError


def test_names_match_slash_alias():
    assert _names_match("儿童肚兜", "儿童肚兜/肚围/护脐带")
    assert _names_match("儿童肚兜/肚围/护脐带", "儿童肚兜/肚围/护脐带")
    assert not _names_match("儿童抹胸", "儿童肚兜/肚围/护脐带")


def _json(data):
    return (200, {"Content-Type": "application/json"}, json.dumps(data, ensure_ascii=False))


@responses.activate
def test_resolve_category_by_walk():
    client = DoudianClient()
    client._fx_token = "tok"

    def options_cb(request):
        cid = "0"
        if "cid=" in request.url:
            cid = request.url.split("cid=")[1].split("&")[0]
        tree = {
            "0": [
                {
                    "id": 100,
                    "name": "服装",
                    "level": 1,
                    "enable": 1,
                    "is_leaf": False,
                    "industry_status": 0,
                }
            ],
            "100": [
                {
                    "id": 200,
                    "name": "女装",
                    "level": 2,
                    "enable": 1,
                    "is_leaf": False,
                    "industry_status": 0,
                }
            ],
            "200": [
                {
                    "id": 300,
                    "name": "连衣裙",
                    "level": 3,
                    "enable": 1,
                    "is_leaf": True,
                    "industry_status": 0,
                }
            ],
        }
        return _json({"code": 0, "data": tree.get(cid, [])})

    responses.add_callback(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/categoryOptionsN",
        callback=options_cb,
    )

    got = resolve_category_by_names(client, "服装", "女装", "连衣裙")
    assert got["category_id"] == 300
    assert got["source"] == "walk"
    assert [p["name"] for p in got["path"]] == ["服装", "女装", "连衣裙"]


@responses.activate
def test_resolve_category_search_fallback():
    client = DoudianClient()
    client._fx_token = "tok"

    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/categoryOptionsN",
        json={
            "code": 0,
            "data": [
                {
                    "id": 1,
                    "name": "其它",
                    "level": 1,
                    "enable": 1,
                    "is_leaf": False,
                    "industry_status": 0,
                }
            ],
        },
        status=200,
    )
    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/searchCategoryN",
        json={
            "code": 0,
            "data": [
                {
                    "id": 1000001526,
                    "name": "遥控车/船",
                    "is_leaf": True,
                    "enable": True,
                    "first_cid": 1000001467,
                    "second_cid": 1000001474,
                    "third_cid": 1000001526,
                    "first_name": "玩具",
                    "second_name": "电动遥控玩具",
                    "third_name": "遥控车/船",
                    "fourth_cid": 0,
                    "fourth_name": "",
                }
            ],
        },
        status=200,
    )

    got = resolve_category_by_names(
        client, "玩具", "电动遥控玩具", "遥控车/船"
    )
    assert got["category_id"] == 1000001526
    assert got["source"] == "search"


@responses.activate
def test_resolve_category_slash_alias_walk():
    """飞书短名「儿童肚兜」应对上平台「儿童肚兜/肚围/护脐带」。"""
    client = DoudianClient()
    client._fx_token = "tok"

    def options_cb(request):
        cid = "0"
        if "cid=" in request.url:
            cid = request.url.split("cid=")[1].split("&")[0]
        tree = {
            "0": [
                {
                    "id": 10,
                    "name": "服装",
                    "level": 1,
                    "enable": 1,
                    "is_leaf": False,
                    "industry_status": 0,
                }
            ],
            "10": [
                {
                    "id": 20,
                    "name": "内衣裤袜",
                    "level": 2,
                    "enable": 1,
                    "is_leaf": False,
                    "industry_status": 0,
                }
            ],
            "20": [
                {
                    "id": 30,
                    "name": "保暖内衣",
                    "level": 3,
                    "enable": 1,
                    "is_leaf": True,
                    "industry_status": 0,
                },
                {
                    "id": 31,
                    "name": "儿童肚兜/肚围/护脐带",
                    "level": 3,
                    "enable": 1,
                    "is_leaf": True,
                    "industry_status": 0,
                },
                {
                    "id": 32,
                    "name": "儿童抹胸/文胸",
                    "level": 3,
                    "enable": 1,
                    "is_leaf": True,
                    "industry_status": 0,
                },
            ],
        }
        return _json({"code": 0, "data": tree.get(cid, [])})

    responses.add_callback(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/categoryOptionsN",
        callback=options_cb,
    )

    got = resolve_category_by_names(client, "服装", "内衣裤袜", "儿童肚兜")
    assert got["category_id"] == 31
    assert got["source"] == "walk"
    assert got["path"][-1]["name"] == "儿童肚兜/肚围/护脐带"


@responses.activate
def test_resolve_category_slash_alias_search():
    """逐级失败时，搜索回退也能用短名命中带 / 的全名。"""
    client = DoudianClient()
    client._fx_token = "tok"

    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/categoryOptionsN",
        json={
            "code": 0,
            "data": [
                {
                    "id": 1,
                    "name": "其它",
                    "level": 1,
                    "enable": 1,
                    "is_leaf": False,
                    "industry_status": 0,
                }
            ],
        },
        status=200,
    )
    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/searchCategoryN",
        json={
            "code": 0,
            "data": [
                {
                    "id": 31,
                    "name": "儿童肚兜/肚围/护脐带",
                    "is_leaf": True,
                    "enable": True,
                    "first_cid": 10,
                    "second_cid": 20,
                    "third_cid": 31,
                    "first_name": "服装",
                    "second_name": "内衣裤袜",
                    "third_name": "儿童肚兜/肚围/护脐带",
                    "fourth_cid": 0,
                    "fourth_name": "",
                }
            ],
        },
        status=200,
    )

    got = resolve_category_by_names(client, "服装", "内衣裤袜", "儿童肚兜")
    assert got["category_id"] == 31
    assert got["source"] == "search"


@responses.activate
def test_resolve_category_not_found():
    client = DoudianClient()
    client._fx_token = "tok"
    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/categoryOptionsN",
        json={"code": 0, "data": []},
        status=200,
    )
    responses.add(
        responses.GET,
        "https://fxg.jinritemai.com/product/tproduct/searchCategoryN",
        json={"code": 0, "data": []},
        status=200,
    )
    with pytest.raises(ProductApiError):
        resolve_category_by_names(client, "不存在A", "不存在B", "不存在C")
