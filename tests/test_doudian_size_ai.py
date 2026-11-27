# -*- coding: utf-8 -*-
"""尺码图 AI（asyncRefetch）单测。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import responses

from doudian.client import DoudianClient
from doudian.publish.product import ProductPublisher
from doudian.publish.size_ai import (
    SIZE_AI_ACTION,
    analyze_size_info_from_image,
    extract_size_fields_from_refetch,
    needs_size_info_ai,
    parse_async_options_url,
    resolve_size_image_paths,
    size_info_already_filled,
)


def test_parse_async_options_url_and_needs():
    parsed = parse_async_options_url(
        "/product/tproduct/getAsyncRefetchSchema"
        f"?action={SIZE_AI_ACTION}&task_id=7712667484838477834"
    )
    assert parsed["action"] == SIZE_AI_ACTION
    assert parsed["task_id"] == "7712667484838477834"
    assert parsed["path"].endswith("getAsyncRefetchSchema")

    assert size_info_already_filled({"size_info_template_id": "123"})
    assert not size_info_already_filled({"size_info": {"size_table": {"title": ""}}})
    assert needs_size_info_ai(
        {}, size_image_url="https://p3-aio.ecombdimg.com/obj/x.jpg"
    )
    assert not needs_size_info_ai(
        {"size_info_template_id": "1"},
        size_image_url="https://p3-aio.ecombdimg.com/obj/x.jpg",
    )


def test_resolve_size_image_paths(tmp_path: Path):
    folder = tmp_path / "尺码图"
    folder.mkdir()
    img = folder / "01.jpg"
    img.write_bytes(b"\xff\xd8\xff")
    paths = resolve_size_image_paths({}, asset_dir=tmp_path)
    assert paths == [img]


def test_extract_size_fields_from_refetch():
    body = {
        "code": 0,
        "data": {
            "status": "success",
            "model": {
                "size_info_template_id": {
                    "id": "size_info_template_id",
                    "value": "999888",
                    "required": True,
                },
                "size_info": {
                    "value": {
                        "size_table": {"title": "t", "config_table": [{"a": 1}]},
                    }
                },
            },
        },
    }
    fields = extract_size_fields_from_refetch(body)
    assert fields["size_info_template_id"] == {"value": "999888"}
    assert fields["size_info"]["value"]["size_table"]["config_table"]


@responses.activate
def test_analyze_size_info_from_image_poll_ok():
    client = DoudianClient(api_base="https://fxg.jinritemai.com")
    client._fx_token = "tok"
    client.set_risk_params(ms_token="ms", a_bogus="ab")
    pub = ProductPublisher(client)
    pub.publish_id = "54172187179574353909792"

    ctx = {
        "category_id": "1000009587",
        "feature": {"session_publish_id": pub.publish_id},
        "token": "n1",
        "n_token": "n1",
    }
    model = {
        "title": {"value": "demo"},
        "pic": {"value": [{"url": "https://cdn/a.jpg"}]},
    }
    img = (
        "https://p3-aio.ecombdimg.com/obj/ecom-shop-material/"
        "jpeg_m_6915decd6e19a76b5cab3b716fa59e64_sx_38995_www1205-582"
    )

    def _start(request):
        assert f"action={SIZE_AI_ACTION}" in request.url
        body = json.loads(request.body.decode("utf-8"))
        assert body["context"]["feature"]["size_info_template_img"] == img
        assert body["trigger_type"] == "manual"
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(
                {
                    "code": 0,
                    "data": {
                        "async_options": {
                            "url": (
                                "/product/tproduct/getAsyncRefetchSchema"
                                f"?action={SIZE_AI_ACTION}&task_id=7712"
                            ),
                            "interval": 10,
                            "timeout": 5000,
                        }
                    },
                }
            ),
        )

    poll_state = {"n": 0}

    def _poll(request):
        assert "task_id=7712" in request.url
        poll_state["n"] += 1
        if poll_state["n"] == 1:
            return (
                200,
                {"Content-Type": "application/json"},
                json.dumps({"code": 0, "data": {"status": "running"}}),
            )
        return (
            200,
            {"Content-Type": "application/json"},
            json.dumps(
                {
                    "code": 0,
                    "data": {
                        "status": "success",
                        "model": {
                            "size_info_template_id": {"value": "4711"},
                            "size_info": {
                                "value": {
                                    "size_table": {
                                        "title": "AI",
                                        "config_table": [{"row": 1}],
                                    }
                                }
                            },
                        },
                    },
                }
            ),
        )

    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/asyncRefetchSchema",
        callback=_start,
    )
    responses.add_callback(
        responses.POST,
        "https://fxg.jinritemai.com/product/tproduct/getAsyncRefetchSchema",
        callback=_poll,
    )

    with patch("doudian.publish.size_ai.sleep_ms", return_value=None):
        body = analyze_size_info_from_image(
            pub,
            image_url=img,
            context=ctx,
            model=model,
        )
    fields = extract_size_fields_from_refetch(body)
    assert fields["size_info_template_id"]["value"] == "4711"
    assert poll_state["n"] >= 2
