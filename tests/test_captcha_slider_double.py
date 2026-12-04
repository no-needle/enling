# -*- coding: utf-8 -*-
"""本地双缺口滑块：合成图匹配（不打外网、不接打码）。"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from pathlib import Path

from common.captcha.slider_double import (  # noqa: E402
    SliderCaptchaError,
    build_human_drag_path,
    drag_dx_by_centers,
    find_gap_box,
    find_gap_x,
    find_slider_offset,
)


def _encode_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def test_drag_dx_by_centers():
    # 同宽：中心差 = 左缘差
    assert abs(drag_dx_by_centers(160, 30, gap_w=40, piece_w=40) - 130) < 1e-6
    # 缺口更宽：中心比左缘更靠右 → dx 更大
    assert drag_dx_by_centers(160, 30, gap_w=50, piece_w=40) > 130


def test_build_human_drag_path_overshoot_then_return():
    """先越过目标再拉回；终点精确落在 (dx, dy)。"""
    path = build_human_drag_path(100.0, 0.0, steps=40, overshoot_px=8.0, jitter_y=0.0)
    assert path
    assert path[-1] == (100.0, 0.0)
    xs = [p[0] for p in path]
    assert max(xs) > 100.0  # 有过冲
    # 过冲出现在终点之前（不是最后一点）
    assert xs.index(max(xs)) < len(xs) - 1
    # 前段平均步长大于后段 → 先快后慢（位移增量）
    mid = len(xs) // 2
    early = [xs[i] - xs[i - 1] for i in range(1, mid)]
    late = [abs(xs[i] - xs[i - 1]) for i in range(mid, len(xs))]
    assert sum(early) / len(early) > sum(late) / len(late)


def test_build_human_drag_path_no_overshoot_when_tiny():
    path = build_human_drag_path(5.0, 0.0, steps=20, jitter_y=0.0)
    assert path[-1] == (5.0, 0.0)
    assert max(p[0] for p in path) <= 5.0 + 1e-6


def test_find_slider_offset_synthetic():
    # 背景含目标纹理；滑块为同纹理 + 透明边 → 匹配应落到 (target_x, target_y)
    bg = np.full((100, 200, 3), 40, dtype=np.uint8)
    cv2.rectangle(bg, (10, 10), (190, 90), (90, 90, 90), -1)
    target_x, target_y = 80, 20
    piece_bgr = np.zeros((40, 40, 3), dtype=np.uint8)
    for i in range(40):
        piece_bgr[i, :] = (i * 3 % 255, 120, 200 - i)
    bg[target_y : target_y + 40, target_x : target_x + 40] = piece_bgr

    slide = np.zeros((50, 50, 4), dtype=np.uint8)
    slide[5:45, 5:45, :3] = piece_bgr
    slide[5:45, 5:45, 3] = 255

    dx, dy, score = find_slider_offset(_encode_png(slide), _encode_png(bg))
    assert abs(dx - target_x) <= 6
    assert abs(dy - target_y) <= 6
    assert score > 0.2


def test_find_slider_offset_rejects_empty():
    with pytest.raises(SliderCaptchaError):
        find_slider_offset(b"", b"abc")


def test_find_gap_x_by_binary_cc():
    # 平背景 + 右侧挖一缺口（深色块），二值连通域应落到缺口左缘附近
    bg = np.full((80, 240, 3), 180, dtype=np.uint8)
    gap_x0, gap_w, gap_y0, gap_h = 140, 36, 15, 40
    bg[gap_y0 : gap_y0 + gap_h, gap_x0 : gap_x0 + gap_w] = (40, 40, 40)

    box = find_gap_box(_encode_png(bg), left_ignore_ratio=0.1)
    assert abs(int(box["x"]) - gap_x0) <= 12
    x = find_gap_x(_encode_png(bg), left_ignore_ratio=0.1)
    assert abs(x - gap_x0) <= 12


def test_find_gap_on_real_captcha_sample():
    sample = Path(
        r"C:\Users\Mayn\.cursor\projects\d-spider-p1\assets"
        r"\image-6bb88599-ce7b-4af8-ac68-cb1818c891c1.png"
    )
    if not sample.is_file():
        pytest.skip("无真实缺口样例图")
    raw = sample.read_bytes()
    box = find_gap_box(raw, left_ignore_ratio=0.18)
    # 样例图宽 346：缺口在右侧中段，不应贴左边拼图也不应贴右边缘
    assert 120 <= int(box["x"]) <= 280
    assert int(box["w"]) >= 20
    assert int(box["h"]) >= 20


def test_edge_match_on_crane_captcha_sample():
    """仙鹤双缺口样例：白描边左块 + 边缘匹配应对准中间真缺口。"""
    sample = Path(
        r"C:\Users\Mayn\.cursor\projects\d-spider-p1\assets"
        r"\image-d0f238e3-d18f-4a05-aab9-6dfff265c466.png"
    )
    if not sample.is_file():
        pytest.skip("无仙鹤缺口样例图")
    box = find_gap_box(sample.read_bytes(), left_ignore_ratio=0.18)
    assert box.get("method") == "edge_match"
    # 目测：拼图约 x=35，真缺口约 x=124（右侧还有诱饵缺口 ~269）
    assert 100 <= int(box["x"]) <= 160
    assert abs(int(box["x"]) - 124) <= 12
    assert "dx" in box
    assert 60 <= int(box["dx"]) <= 120
    assert abs(int(box["piece_x"]) - 35) <= 8


def test_edge_match_on_pyramid_captcha_sample():
    """几何体双缺口：左右凸耳真缺口在右；上下凹槽是诱饵，不应被选中。"""
    sample = Path(
        r"C:\Users\Mayn\.cursor\projects\d-spider-p1\assets"
        r"\image-e32e37f3-5b82-4627-a357-9a40e3222958.png"
    )
    if not sample.is_file():
        pytest.skip("无几何体缺口样例图")
    box = find_gap_box(sample.read_bytes(), left_ignore_ratio=0.18)
    assert box.get("method") == "edge_match"
    # 真缺口约 x=198；中间诱饵约 x=110 不得入选
    assert 170 <= int(box["x"]) <= 230
    assert int(box["x"]) >= 160
    assert 130 <= int(box["dx"]) <= 200
    # 拼图外接框应接近方形，不要扁条半框
    assert int(box["h"]) >= 32
    assert abs(int(box["w"]) / max(1, int(box["h"])) - 1.0) <= 0.55


def test_edge_match_on_desert_captcha_sample():
    """沙漠双缺口：真缺口在中（上/左凸耳同形），右侧异形是诱饵。"""
    sample = Path(
        r"C:\Users\Mayn\.cursor\projects\d-spider-p1\assets"
        r"\image-1b56a019-1532-4604-b15e-f43fa51fd778.png"
    )
    if not sample.is_file():
        pytest.skip("无沙漠缺口样例图")
    box = find_gap_box(sample.read_bytes(), left_ignore_ratio=0.18)
    assert box.get("method") == "edge_match"
    assert 20 <= int(box["piece_x"]) <= 55
    # 真缺口约 x=173；诱饵约 x=281
    assert 150 <= int(box["x"]) <= 200
    assert 110 <= int(box["dx"]) <= 160


def test_edge_match_on_grass_captcha_sample():
    """草地双缺口：真缺口在中（上凸/下凹），右侧左右朝向是诱饵。"""
    sample = Path(
        r"C:\Users\Mayn\.cursor\projects\d-spider-p1\assets"
        r"\image-80c9771f-c893-4fd2-9d99-cb5723920f1b.png"
    )
    if not sample.is_file():
        pytest.skip("无草地缺口样例图")
    box = find_gap_box(sample.read_bytes(), left_ignore_ratio=0.18)
    assert box.get("method") == "edge_match"
    assert 20 <= int(box["piece_x"]) <= 55
    # 真缺口约 x=170；诱饵约 x=272
    assert 145 <= int(box["x"]) <= 200
    assert 110 <= int(box["dx"]) <= 160
