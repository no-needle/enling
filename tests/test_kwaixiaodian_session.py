"""快手小店 Session / photo_list：纯函数 + mock HTTP（不连外网）。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import responses

from kwaixiaodian.client import (
    DEFAULT_API_BASE,
    PHOTO_LIST_PATH,
    PHOTO_LIST_SERVICE_CODE,
    TOKEN_COOKIE_NAME,
    KwaixiaodianClient,
    PhotoListError,
    default_seven_day_window,
    value_field,
)
from kwaixiaodian.session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    filter_kwaixiaodian_cookies,
    format_cdp_setup_help,
    import_cookie_header,
    parse_cookie_header,
    write_session_payload,
)


def test_format_cdp_setup_help_points_to_cookie_import():
    text = format_cdp_setup_help()
    assert "kwaixiaodian" in text
    assert "import-cookie" in text


def test_parse_cookie_header():
    got = parse_cookie_header(
        "Cookie: did=d1; kshop.api_st=st1; kshop.api_ph=ph1; foo=bar"
    )
    names = {c["name"]: c["value"] for c in got}
    assert names["did"] == "d1"
    assert names["kshop.api_st"] == "st1"


def test_import_cookie_header(tmp_path: Path):
    path, payload = import_cookie_header(
        "did=d1; kshop.api_st=st-abc; kshop.api_ph=ph1",
        session_path=tmp_path / "s.json",
    )
    assert path.is_file()
    assert payload["token"] == "st-abc"
    assert payload["domain"] == "syt.kwaixiaodian.com"
    assert "kwaixiaodian.com" in payload["api_base"]


def test_filter_kwaixiaodian_cookies():
    raw = [
        {
            "name": "kshop.api_st",
            "value": "s1",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
        {"name": "other", "value": "x", "domain": ".google.com", "path": "/"},
        {
            "name": "did",
            "value": "d1",
            "domain": "syt.kwaixiaodian.com",
            "path": "/",
        },
    ]
    got = filter_kwaixiaodian_cookies(raw)
    names = {c["name"] for c in got}
    assert names == {"kshop.api_st", "did"}


def test_cookies_to_session_payload_requires_all():
    with pytest.raises(SessionImportError):
        cookies_to_session_payload(
            [
                {
                    "name": "did",
                    "value": "1",
                    "domain": ".kwaixiaodian.com",
                    "path": "/",
                }
            ]
        )


def test_write_and_load_session(tmp_path: Path):
    cookies = [
        {
            "name": "did",
            "value": "d-load",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
        {
            "name": TOKEN_COOKIE_NAME,
            "value": "st-load",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
        {
            "name": "kshop.api_ph",
            "value": "ph-load",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
    ]
    payload = cookies_to_session_payload(cookies)
    path = tmp_path / "sess.json"
    write_session_payload(payload, path)

    client = KwaixiaodianClient()
    client.load_session(path)
    assert client.token == "st-load"
    assert client.session.cookies.get(TOKEN_COOKIE_NAME) == "st-load"


def test_value_field_and_seven_day_window():
    assert value_field(1) == {"value": [1]}
    assert value_field("ALL") == {"value": ["ALL"]}
    window = default_seven_day_window(today=date(2026, 11, 20))
    assert window["current_start"] == "2026-11-13"
    assert window["current_end"] == "2026-11-19"
    assert window["compare_start"] == "2026-11-06"
    assert window["compare_end"] == "2026-11-12"


def test_build_photo_list_body_shape():
    client = KwaixiaodianClient()
    body = client.build_photo_list_body(
        page_num=1,
        page_size=10,
        current_start="2026-11-13",
        current_end="2026-11-19",
        compare_start="2026-11-06",
        compare_end="2026-11-12",
    )
    assert body["serviceCode"] == PHOTO_LIST_SERVICE_CODE
    param = body["param"]
    assert param["timeRange"] == {"value": ["SEVEN_DAY"]}
    assert param["pageNum"] == {"value": [1]}
    assert param["pageSize"] == {"value": [10]}
    assert param["sortField"] == {"value": ["uploadTime"]}
    raw = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    # 与浏览器成功抓包 content-length 对齐
    assert len(raw.encode("utf-8")) == 423


@responses.activate
def test_photo_list_success(tmp_path: Path):
    cookies = [
        {
            "name": "did",
            "value": "d1",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
        {
            "name": TOKEN_COOKIE_NAME,
            "value": "st1",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
        {
            "name": "kshop.api_ph",
            "value": "ph1",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
    ]
    path = tmp_path / "s.json"
    write_session_payload(cookies_to_session_payload(cookies), path)

    url = f"{DEFAULT_API_BASE}{PHOTO_LIST_PATH}"
    responses.add(
        responses.POST,
        url,
        json={
            "result": 200,
            "data": {"data": [{"photoId": "p1"}], "total": 1, "columnsData": []},
        },
        status=200,
    )

    client = KwaixiaodianClient()
    client.load_session(path)
    data = client.photo_list(
        page_num=1,
        page_size=10,
        current_start="2026-11-13",
        current_end="2026-11-19",
        compare_start="2026-11-06",
        compare_end="2026-11-12",
    )
    assert data["result"] == 200
    assert data["data"]["total"] == 1
    assert len(responses.calls) == 1
    sent = json.loads(responses.calls[0].request.body)
    assert sent["param"]["pageNum"]["value"] == [1]


@responses.activate
def test_photo_list_raises_on_business_error(tmp_path: Path):
    cookies = [
        {
            "name": "did",
            "value": "d1",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
        {
            "name": TOKEN_COOKIE_NAME,
            "value": "st1",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
        {
            "name": "kshop.api_ph",
            "value": "ph1",
            "domain": ".kwaixiaodian.com",
            "path": "/",
        },
    ]
    path = tmp_path / "s.json"
    write_session_payload(cookies_to_session_payload(cookies), path)
    responses.add(
        responses.POST,
        f"{DEFAULT_API_BASE}{PHOTO_LIST_PATH}",
        json={"result": 500, "errorMsg": "内部系统繁忙", "data": {}},
        status=200,
    )
    client = KwaixiaodianClient()
    client.load_session(path)
    with pytest.raises(PhotoListError):
        client.photo_list(
            current_start="2026-11-13",
            current_end="2026-11-19",
            compare_start="2026-11-06",
            compare_end="2026-11-12",
        )
