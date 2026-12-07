# -*- coding: utf-8 -*-
"""天猫登录纯 NC「向右滑动验证」：慢速拖到底与通过判定。"""

from __future__ import annotations

from tmall.browser import slider_captcha as sc


def test_pure_nc_texts_cover_slide_to_verify():
    assert "向右滑动验证" in sc.CAPTCHA_TEXTS
    assert "向右滑动验证" in sc.PURE_NC_TEXTS
    assert "验证通过" in sc.PASS_TEXTS


def test_drag_to_track_end_is_slow_without_overshoot(monkeypatch):
    calls: list[dict] = []

    class _FakeLoc:
        def bounding_box(self):
            return {"x": 10, "y": 20, "width": 40, "height": 40}

        def is_visible(self):
            return True

    class _FakePage:
        def wait_for_timeout(self, _ms):
            return None

    drag = _FakeLoc()
    track = _FakeLoc()
    track.bounding_box = lambda: {"x": 10, "y": 20, "width": 300, "height": 40}

    monkeypatch.setattr(sc, "_pick_drag", lambda _p: drag)
    monkeypatch.setattr(sc, "_pick_track", lambda _p: track)
    monkeypatch.setattr(sc, "_nc_already_passed", lambda _p: True)
    monkeypatch.setattr(
        sc,
        "human_drag",
        lambda page, slider, dx, dy=0.0, **kw: calls.append(
            {"dx": dx, "dy": dy, **kw}
        ),
    )

    assert sc._drag_to_track_end(_FakePage()) is True
    assert len(calls) == 1
    assert calls[0]["dx"] >= 250
    assert calls[0]["steps"] >= 70
    assert calls[0]["hold_ms"] >= 250
    assert calls[0]["overshoot_px"] == 0.0


def test_captcha_actionable_false_when_passed(monkeypatch):
    monkeypatch.setattr(sc, "_nc_already_passed", lambda _p: True)
    assert sc.captcha_actionable(object()) is False
