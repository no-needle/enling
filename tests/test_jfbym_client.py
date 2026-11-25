# -*- coding: utf-8 -*-
"""云码客户端（responses mock，不打外网）。"""

from __future__ import annotations

import base64
import json

import pytest
import responses

from common.jfbym import JfbymClient, JfbymError, to_base64, types
from common.jfbym.client import parse_result_data
from common.jfbym.config import JfbymConfigError, load_jfbym_config


def test_to_base64_bytes_and_data_url():
    raw = b"\x89PNG"
    assert to_base64(raw) == base64.b64encode(raw).decode("ascii")
    data_url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    assert to_base64(data_url) == base64.b64encode(raw).decode("ascii")


def test_parse_result_ok():
    assert (
        parse_result_data({"code": 10000, "msg": "识别成功", "data": {"data": "3849"}})
        == "3849"
    )


def test_parse_result_fail_code():
    with pytest.raises(JfbymError, match="code=10001"):
        parse_result_data({"code": 10001, "msg": "余额不足", "data": {}})


def test_load_config(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JFBYM_TOKEN", "tok_abc")
    monkeypatch.setenv("JFBYM_TIMEOUT_SEC", "15")
    cfg = load_jfbym_config()
    assert cfg["token"] == "tok_abc"
    assert cfg["timeout_sec"] == 15.0


@responses.activate
def test_recognize_success(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JFBYM_TOKEN", "test-token-xyz")
    responses.add(
        responses.POST,
        "http://api.jfbym.com/api/YmServer/customApi",
        json={"code": 10000, "msg": "识别成功", "data": {"data": "AB12"}},
        status=200,
    )
    client = JfbymClient()
    got = client.recognize(b"fake-img", type_id=types.COMMON_ALPHA_5_8)
    assert got == "AB12"
    body = json.loads(responses.calls[0].request.body.decode("utf-8"))
    assert body["token"] == "test-token-xyz"
    assert body["type"] == types.COMMON_ALPHA_5_8
    assert body["image"]


@responses.activate
def test_recognize_slider_distance(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JFBYM_TOKEN", "test-token-xyz")
    responses.add(
        responses.POST,
        "http://api.jfbym.com/api/YmServer/customApi",
        json={"code": 10000, "msg": "识别成功", "data": {"data": "128.5"}},
        status=200,
    )
    client = JfbymClient()
    dist = client.recognize_slider_distance(b"bg")
    assert dist == 128.5
    body = json.loads(responses.calls[0].request.body.decode("utf-8"))
    assert body["type"] == types.DOUYIN_SLIDER_DISTANCE


@responses.activate
def test_recognize_slider_pair(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("JFBYM_TOKEN", "test-token-xyz")
    responses.add(
        responses.POST,
        "http://api.jfbym.com/api/YmServer/customApi",
        json={"code": 10000, "msg": "识别成功", "data": {"data": "66"}},
        status=200,
    )
    client = JfbymClient()
    ans = client.recognize_slider_pair(
        slide_image=b"s", background_image=b"b"
    )
    assert ans == "66"
    body = json.loads(responses.calls[0].request.body.decode("utf-8"))
    assert "slide_image" in body and "background_image" in body


def test_recognize_requires_token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("JFBYM_TOKEN", raising=False)
    client = JfbymClient()
    with pytest.raises(JfbymConfigError):
        client.recognize(b"x", type_id="10110")
