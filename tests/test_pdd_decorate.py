# -*- coding: utf-8 -*-
"""商详装修（decoration）单测：楼层结构、宽高读取、body 拼装。

不联网：``client.api_post`` 用 Mock 记录请求体。
"""

from unittest.mock import Mock

import pytest

from pdd import decorate


def test_image_floor_shape():
    floor = decorate.image_floor("https://pfs.pinduoduo.com/a.jpeg", 984, 1500)
    assert floor == {
        "type": "image",
        "content_list": [
            {"img_url": "https://pfs.pinduoduo.com/a.jpeg", "file_id": None,
             "width": 984, "height": 1500}
        ],
    }


@pytest.mark.parametrize("url,width,height", [
    ("", 1, 1),
    ("/local/a.jpg", 1, 1),
    ("https://pfs.pinduoduo.com/a.jpeg", 0, 100),
    ("https://pfs.pinduoduo.com/a.jpeg", 100, 0),
])
def test_image_floor_rejects_bad_input(url, width, height):
    with pytest.raises(decorate.DecorationError):
        decorate.image_floor(url, width, height)


def test_image_size_reads_png(tmp_path):
    from PIL import Image

    path = tmp_path / "x.png"
    Image.new("RGB", (37, 21), "white").save(path)
    assert decorate.image_size(path) == (37, 21)


def test_image_size_missing_file(tmp_path):
    with pytest.raises(decorate.DecorationError):
        decorate.image_size(tmp_path / "nope.png")


def test_save_image_floors_builds_ordered_body():
    client = Mock()
    client.api_post.return_value = {"success": True, "result": True}
    images = [
        {"url": "https://pfs.pinduoduo.com/1.jpeg", "width": 1200, "height": 1500},
        {"url": "https://pfs.pinduoduo.com/2.jpeg", "width": 1000, "height": 1200},
    ]
    assert decorate.save_image_floors(
        client, goods_id=1038159487501, goods_commit_id=207921988723, images=images
    )["result"] is True
    path, = [call.args[0] for call in client.api_post.call_args_list]
    body = client.api_post.call_args.kwargs["json_body"]
    assert path == decorate.DECORATION_SAVE_PATH
    assert body["goods_id"] == 1038159487501
    assert body["goods_commit_id"] == 207921988723
    assert [f["content_list"][0]["img_url"][-6:] for f in body["decoration_floor_list"]] == [
        "1.jpeg", "2.jpeg"
    ]


def test_save_image_floors_rejects_empty():
    with pytest.raises(decorate.DecorationError):
        decorate.save_image_floors(Mock(), goods_id=1, goods_commit_id=2, images=[])


def test_local_path_uploads_and_measures(tmp_path):
    from PIL import Image

    path = tmp_path / "detail.png"
    Image.new("RGB", (40, 60), "white").save(path)
    galerie = Mock()
    galerie.upload_image.return_value = "https://pfs.pinduoduo.com/uploaded.png"
    floor = decorate._floor_from_item(str(path), galerie=galerie)
    assert floor["content_list"][0] == {
        "img_url": "https://pfs.pinduoduo.com/uploaded.png",
        "file_id": None,
        "width": 40,
        "height": 60,
    }
    galerie.upload_image.assert_called_once()


def test_local_path_without_galerie_is_rejected(tmp_path):
    from PIL import Image

    path = tmp_path / "detail.png"
    Image.new("RGB", (4, 6), "white").save(path)
    with pytest.raises(decorate.DecorationError):
        decorate._floor_from_item(str(path), galerie=None)
