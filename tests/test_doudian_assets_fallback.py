# -*- coding: utf-8 -*-
"""选择素材缺失时回退「其他图片」zip（不连外网）。"""

from __future__ import annotations

import pytest

from doudian.publish.feishu.assets import (
    AssetError,
    pick_zip_attachment,
    resolve_material_zip_attachment,
)


def test_pick_zip_attachment_prefers_zip_over_image():
    field = [
        {"name": "a.jpg", "file_token": "img1", "type": "image/jpeg"},
        {
            "name": "本色刀纸.zip",
            "attachmentToken": "zip1",
            "mimeType": "application/x-zip-compressed",
        },
    ]
    att = pick_zip_attachment(field)
    assert att is not None
    assert att["attachmentToken"] == "zip1"


def test_resolve_falls_back_to_其他图片():
    product = {
        "选择素材": [{"text": "空关联", "type": "text"}],
        "其他图片": [
            {
                "name": "会阴冷敷垫.zip",
                "attachmentToken": "tok_other",
                "mimeType": "application/x-zip-compressed",
                "extra": '{"bitablePerm":{}}',
            }
        ],
    }
    att, source = resolve_material_zip_attachment(product)
    assert source == "其他图片"
    assert att["attachmentToken"] == "tok_other"


def test_resolve_raises_when_no_zip():
    with pytest.raises(AssetError, match="其他图片"):
        resolve_material_zip_attachment(
            {"选择素材": [], "其他图片": [], "素材附件": []}
        )
