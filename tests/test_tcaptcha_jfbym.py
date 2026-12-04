# -*- coding: utf-8 -*-
"""腾讯滑块云码单图可复用入口（不打外网）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from common.captcha import SliderCaptchaError, solve_tencent_slider_with_jfbym
from common.captcha import tcaptcha_slider as mod


def _minimal_png(width: int = 340, height: int = 200) -> bytes:
    import struct

    return (
        b"\x89PNG\r\n\x1a\n"
        + b"\x00\x00\x00\x0dIHDR"
        + struct.pack(">II", width, height)
        + b"\x00" * 8
    )


def test_solve_tencent_slider_with_jfbym_success(monkeypatch: pytest.MonkeyPatch):
    page = MagicMock()
    frame = MagicMock()
    frame_loc = MagicMock()
    drag = MagicMock()

    monkeypatch.setattr(
        mod,
        "_wait_tcaptcha_ready",
        lambda *_a, **_k: (frame, frame_loc),
    )
    monkeypatch.setattr(mod, "_pick_drag", lambda *_a, **_k: (drag, ".tc-slider-normal"))
    monkeypatch.setattr(
        mod,
        "_fetch_clean_bg_display",
        lambda *_a, **_k: (
            _minimal_png(),
            340,
            200,
            {"nat_w": 340, "source": "fetch", "piece_w": 60.0},
        ),
    )
    monkeypatch.setattr(mod, "_as_playwright_frame", lambda *_a, **_k: frame)
    monkeypatch.setattr(mod, "_fetch_piece_png", lambda *_a, **_k: _minimal_png(60, 60))
    monkeypatch.setattr(mod, "_piece_left", lambda *_a, **_k: 20.0)
    monkeypatch.setattr(mod, "_thumb_left", lambda *_a, **_k: 10.0)
    # 拖前 iframe 仍在；拖后关闭（模拟过码）
    state = {"dragged": False}

    def fake_gone(*_a, **_k):
        return bool(state["dragged"])

    def fake_drag(*_a, **_k):
        state["dragged"] = True

    monkeypatch.setattr(mod, "_iframe_gone", fake_gone)
    monkeypatch.setattr(mod, "human_drag", fake_drag)
    monkeypatch.setattr(mod.time, "sleep", lambda *_a, **_k: None)
    page.frames = []

    client = MagicMock()
    client.token_configured = True
    client.recognize_slider_pair_distance.return_value = 128.0

    result = solve_tencent_slider_with_jfbym(
        page, client=client, retry=2, wait_iframe_sec=1.0
    )
    # 对齐抖店：优先双图 22222；dx = 云码距离
    assert result["dx"] == 128.0
    assert result["dist_css"] == 128.0
    assert result["mode"] == "jfbym_double"
    assert result["via"] == "pair-22222"
    client.recognize_slider_pair_distance.assert_called()
    kwargs = client.recognize_slider_pair_distance.call_args.kwargs
    assert kwargs.get("type_id") == "22222"
    client.recognize_slider_distance.assert_not_called()


def test_solve_tencent_slider_with_jfbym_requires_token(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        mod,
        "_wait_tcaptcha_ready",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("不应等到 iframe")),
    )
    client = MagicMock()
    client.token_configured = False
    with pytest.raises(SliderCaptchaError, match="JFBYM_TOKEN"):
        solve_tencent_slider_with_jfbym(MagicMock(), client=client)


def test_reload_only_if_same_puzzle_never_clicks_reload(
    monkeypatch: pytest.MonkeyPatch,
):
    """失败后只等自动换题，绝不点刷新按钮（腾讯会自换图）。"""
    frame = MagicMock()
    clicks: list[int] = []

    monkeypatch.setattr(mod, "_bg_fingerprint", lambda *_a, **_k: "B")
    monkeypatch.setattr(
        mod,
        "_click_tcaptcha_reload",
        lambda *_a, **_k: clicks.append(1),
    )
    monkeypatch.setattr(
        mod,
        "_wait_bg_changed_or_stable",
        lambda *_a, **_k: "B",
    )
    monkeypatch.setattr(mod.time, "sleep", lambda *_a, **_k: None)
    out = mod._reload_only_if_same_puzzle(frame, fingerprint_before_drag="A")
    assert out == "B"
    assert clicks == []


def test_reload_only_if_same_puzzle_waits_without_click_when_unchanged(
    monkeypatch: pytest.MonkeyPatch,
):
    frame = MagicMock()
    clicks: list[int] = []
    wait_calls: list[str] = []

    monkeypatch.setattr(mod, "_bg_fingerprint", lambda *_a, **_k: "A")
    monkeypatch.setattr(
        mod,
        "_click_tcaptcha_reload",
        lambda *_a, **_k: clicks.append(1),
    )

    def fake_wait(_frame, *, previous, timeout_sec=2.5):
        wait_calls.append(previous)
        return "A"

    monkeypatch.setattr(mod, "_wait_bg_changed_or_stable", fake_wait)
    monkeypatch.setattr(mod.time, "sleep", lambda *_a, **_k: None)
    out = mod._reload_only_if_same_puzzle(frame, fingerprint_before_drag="A")
    assert out == "A"
    assert clicks == []
    assert wait_calls == ["A"]


def test_solve_jfbym_stops_when_should_abort(monkeypatch: pytest.MonkeyPatch):
    """getCode 已到 / 调用方 abort：不得继续识别或拖动。"""
    page = MagicMock()
    frame = MagicMock()
    frame_loc = MagicMock()
    calls: list[str] = []

    monkeypatch.setattr(
        mod,
        "_wait_tcaptcha_ready",
        lambda *_a, **_k: (frame, frame_loc),
    )
    monkeypatch.setattr(
        mod, "_pick_drag", lambda *_a, **_k: (MagicMock(), ".tc-slider-normal")
    )
    monkeypatch.setattr(mod, "_iframe_gone", lambda *_a, **_k: False)
    monkeypatch.setattr(mod.time, "sleep", lambda *_a, **_k: None)

    def boom_fetch(*_a, **_k):
        calls.append("fetch")
        raise AssertionError("abort 后不应再取图")

    monkeypatch.setattr(mod, "_fetch_clean_bg_display", boom_fetch)
    monkeypatch.setattr(mod, "_as_playwright_frame", lambda *_a, **_k: frame)

    client = MagicMock()
    client.token_configured = True

    out = solve_tencent_slider_with_jfbym(
        page,
        client=client,
        retry=3,
        wait_iframe_sec=1.0,
        should_abort=lambda: True,
    )
    assert out.get("stopped") == "abort"
    assert out.get("ok") is True
    assert calls == []
    client.recognize_slider_distance.assert_not_called()
