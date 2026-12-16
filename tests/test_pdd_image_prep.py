# -*- coding: utf-8 -*-
"""详情图缩略日志必须打印实际输出尺寸的回归测试。"""

from pdd import image_prep


def _make_image(path, size):
    from PIL import Image

    Image.new("RGB", size, (245, 245, 245)).save(path, format="JPEG", quality=95)


def test_detail_thumb_logs_actual_size_and_keeps_square(monkeypatch, tmp_path):
    messages = []
    monkeypatch.setattr(
        image_prep.logger,
        "info",
        lambda message, *args: messages.append(message % args),
    )

    square_src = tmp_path / "01.jpg"
    square_dst = tmp_path / "01_thumb.jpg"
    _make_image(square_src, (1200, 1200))

    square_result = image_prep.make_detail_thumb(square_src, square_dst)
    square_actual = image_prep.image_size_header(square_dst)

    # 1200x1200 本来就在 1200x1500 上限内，必须保持原尺寸，不能补成 1200x1500。
    assert (square_result["width"], square_result["height"]) == (1200, 1200)
    assert square_actual == (1200, 1200)
    assert "1200x1200 -> 1200x1200" in messages[-1]

    tall_src = tmp_path / "月子披肩详情页_02.jpg"
    tall_dst = tmp_path / "tall_thumb.jpg"
    _make_image(tall_src, (1200, 2081))

    tall_result = image_prep.make_detail_thumb(tall_src, tall_dst)
    tall_actual = image_prep.image_size_header(tall_dst)

    # 长图等比缩到高度 1500，宽度随比例变化；日志必须打印实际缩放后的尺寸。
    assert tall_result["height"] == 1500
    assert 480 <= tall_result["width"] <= 1200
    assert (tall_result["width"], tall_result["height"]) == tall_actual
    assert f"1200x2081 -> {tall_actual[0]}x{tall_actual[1]}" in messages[-1]
    assert "1200x2081 -> 1200x1500" not in messages[-1]
