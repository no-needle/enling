"""图片直传（pdd.galerie）：三段式链路、桶常量、URL 提取。

用 responses mock 三个接口，不打外网。真实上传过一次（16855B PNG → 3963B JPEG），
这里只钉住「调用顺序 + 请求体 + 出参解析」。
"""

from __future__ import annotations

import pytest
import responses

from pdd import galerie as G


def _client():
    from pdd.client import PddClient

    client = PddClient(min_interval_ms=0)
    client.session.cookies.set("PASS_ID", "t", domain=".pinduoduo.com", path="/")
    return client


def test_bucket_constants_and_purpose_map():
    assert G.BUCKET_GOODS_IMAGE == "mms-goods-image"
    assert G.BUCKET_MATERIAL == "mms-material-img"
    assert G.BUCKET_DETAIL == "detail"
    assert G.BUCKET_VIDEO == "video"
    assert G.BUCKET_BY_PURPOSE["material"] == G.BUCKET_MATERIAL
    assert G.BUCKET_BY_PURPOSE["main"] == G.BUCKET_GOODS_IMAGE


@responses.activate
def test_upload_image_three_steps(tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    responses.add(
        responses.POST,
        "https://mms.pinduoduo.com/galerie/business/get_signature",
        json={"success": True, "result": {"signature": "sig-abc"}},
        status=200,
    )
    responses.add(
        responses.POST,
        "https://file.pinduoduo.com/api/galerie/get_endpoint",
        json={"endpoint": "file.pinduoduo.com", "endpoints": ["file.pinduoduo.com"]},
        status=200,
    )
    responses.add(
        responses.POST,
        "https://file.pinduoduo.com/v3/store_image",
        json={"url": "https://pfs.pinduoduo.com/x.jpeg", "width": 2000, "height": 2000},
        status=200,
    )

    url = G.PddGalerie(_client()).upload_image(img)
    assert url == "https://pfs.pinduoduo.com/x.jpeg"

    paths = [c.request.url for c in responses.calls]
    assert "get_signature" in paths[0]
    assert "get_endpoint" in paths[1]
    assert "store_image" in paths[2]


@responses.activate
def test_upload_uses_given_bucket_tag(tmp_path):
    img = tmp_path / "a.jpg"
    img.write_bytes(b"\xff\xd8\xff" + b"0" * 32)

    responses.add(
        responses.POST,
        "https://mms.pinduoduo.com/galerie/business/get_signature",
        json={"success": True, "result": {"signature": "s"}},
        status=200,
    )
    responses.add(
        responses.POST,
        "https://file.pinduoduo.com/api/galerie/get_endpoint",
        json={"endpoint": "file.pinduoduo.com", "endpoints": ["file.pinduoduo.com"]},
        status=200,
    )
    responses.add(
        responses.POST,
        "https://file.pinduoduo.com/v3/store_image",
        json={"url": "https://img.pddpic.com/mms-material-img/a.jpeg"},
        status=200,
    )

    G.PddGalerie(_client(), bucket_tag=G.BUCKET_MATERIAL).upload_image(img)
    first_body = responses.calls[0].request.body
    assert b"mms-material-img" in first_body


def test_extract_url_from_nested_response():
    """出参形态不统一：有时顶层 url，有时埋在 processed_urls 里。"""
    extract = getattr(G.PddGalerie, "_extract_url")
    assert extract({"url": "https://a/b.jpeg"}) == "https://a/b.jpeg"
    assert extract({"processed_urls": ["https://c/d.jpeg"]}) == "https://c/d.jpeg"
    assert extract({"deep": {"list": [{"url": "https://e/f.jpeg"}]}}) == "https://e/f.jpeg"
    assert extract({}) is None


def test_extract_host_from_endpoint_response():
    extract = getattr(G.PddGalerie, "_extract_host")
    assert extract({"endpoint": "file.pinduoduo.com"}) == "file.pinduoduo.com"
    assert extract({"endpoints": ["a.pinduoduo.com", "b.pinduoduo.com"]}) == "a.pinduoduo.com"
    assert extract({}) is None
