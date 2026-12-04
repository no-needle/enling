"""验证码检测与人工等待（不连浏览器）。"""

from __future__ import annotations

import pytest

from doudian.publish import human_gate
from doudian.publish.human_gate import (
    CaptchaDetected,
    CaptchaWaitTimeout,
    _png_size,
    _scaled_drag_distance,
    ensure_page_no_captcha,
    looks_like_captcha_text,
    page_shows_captcha,
    solve_captcha_with_jfbym,
    wait_for_human_captcha,
)


def test_looks_like_captcha_text():
    assert looks_like_captcha_text("请完成滑块验证")
    assert looks_like_captcha_text("captcha required")
    assert not looks_like_captcha_text("类目不存在")


def test_page_shows_captcha_none():
    assert page_shows_captcha(None) == (False, "")


def test_page_shows_captcha_checks_iframe():
    """主文档无码时，仍应检查 iframe。"""

    class _Frame:
        def evaluate(self, _script: str):
            return {"hit": True, "via": "text:请完成下列验证"}

    class _Page:
        url = "https://fxg.jinritemai.com/login/common"
        frames = []

        def evaluate(self, _script: str):
            return {"hit": False, "via": ""}

    page = _Page()
    page.frames = [page, _Frame()]
    hit, via = page_shows_captcha(page)
    assert hit is True
    assert "请完成下列验证" in via


def test_wait_disabled_raises(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_CAPTCHA_WAIT", "0")
    with pytest.raises(CaptchaDetected, match="滑块"):
        wait_for_human_captcha(reason="出现滑块")


def test_wait_timeout_without_page(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_CAPTCHA_WAIT", "1")
    monkeypatch.setenv("DOUDIAN_CAPTCHA_WAIT_SECONDS", "0.4")
    monkeypatch.setenv("DOUDIAN_CAPTCHA_POLL_SECONDS", "0.1")
    with pytest.raises(CaptchaWaitTimeout):
        wait_for_human_captcha(reason="测试超时", page=None)


class _FakePage:
    def __init__(self, results: list[dict]):
        self._results = list(results)
        self.url = "https://fxg.jinritemai.com/ffa/g/create"

    def evaluate(self, _script: str):
        if not self._results:
            return {"hit": False, "via": ""}
        return self._results.pop(0)


def test_png_size_and_scale():
    # struct：标准库，拼一个最小 PNG 头（宽 550、高 330）
    import struct

    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 550, 330)
    assert _png_size(png) == (550, 330)
    assert _png_size(b"not-png") is None
    # 设备像素 550 → CSS 275：云码距离要减半后再拖
    assert _scaled_drag_distance(100.0, img_width=550, css_width=275) == 50.0
    assert _scaled_drag_distance(100.0, img_width=0, css_width=275) == 100.0
    assert human_gate._image_width_px(png) == 550.0


def test_fetch_image_bytes_data_url():
    import base64

    raw = b"\x89PNG\r\n\x1a\nfake"
    data_url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    got = human_gate._fetch_image_bytes(page=object(), ctx=object(), url=data_url)
    assert got == raw


def test_acquire_slider_pair_uses_slide_and_restored_bg(
    monkeypatch: pytest.MonkeyPatch,
):
    """官方双图：slide 截拼图块，bg 优先 CDN（还原底图）。"""
    meta = {
        "bgKind": "img",
        "bgSrc": "https://example.com/bg.png",
        "pieceSrc": "",
        "cssW": 340,
        "pieceCssW": 48,
        "panelCssW": 340,
    }

    class _Loc:
        def __init__(self, tag: str):
            self.tag = tag

        def screenshot(self, **_k):
            return b"\x89PNG\r\n\x1a\n" + self.tag.encode()

        def bounding_box(self):
            return {"width": 48 if self.tag == "PIECE" else 340, "height": 48}

    class _Ctx:
        def locator(self, sel: str):
            tag = "PIECE" if "piece" in sel else "BG"
            return type("L", (), {"first": _Loc(tag)})()

        def evaluate(self, *_a, **_k):
            return True

    monkeypatch.setattr(
        human_gate,
        "_fetch_image_bytes",
        lambda **k: b"\x89PNG\r\n\x1a\nFETCHBG" if "bg" in (k.get("url") or "") else b"",
    )
    slide, bg, css_w, source = human_gate._acquire_slider_pair_images(
        object(), _Ctx(), meta
    )
    assert slide.endswith(b"PIECE")
    assert bg.endswith(b"FETCHBG")
    assert source == "fetch-bg"
    assert css_w == 340


def test_disambiguate_prefers_local_when_jfbym_hits_distractor():
    """样例双星缺口：云码若给出干扰口距离，应被本地主峰覆盖。"""
    from pathlib import Path

    sample = Path(
        r"C:\Users\Mayn\.cursor\projects\d-spider-p1\assets"
        r"\image-fa7165c3-52a8-4ab4-9f05-e29256adcd1b.png"
    )
    if not sample.is_file():
        pytest.skip("无样例图")
    raw = sample.read_bytes()
    # 干扰口约在 x=156 → dx≈146；真缺口 dx≈246
    dx, via = human_gate._disambiguate_drag_distance(raw, 146.0, img_width=342)
    assert via.startswith("local_edge")
    assert dx > 200
    # 云码已接近真缺口时不覆盖
    dx2, via2 = human_gate._disambiguate_drag_distance(raw, 245.0, img_width=342)
    assert via2 == "jfbym"
    assert abs(dx2 - 245.0) < 1e-6


def test_solve_disabled_by_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_CAPTCHA_JFBYM", "0")
    assert solve_captcha_with_jfbym(object(), stage="登录") is False


def test_solve_retries_when_bg_missing_then_gives_up(monkeypatch: pytest.MonkeyPatch):
    """定位不到背景时必须重试满 attempts，禁止 attempt=1 立刻转人工。"""
    monkeypatch.setenv("DOUDIAN_CAPTCHA_JFBYM", "1")
    monkeypatch.setenv("DOUDIAN_CAPTCHA_JFBYM_ATTEMPTS", "3")
    monkeypatch.setattr(human_gate.time, "sleep", lambda *_a, **_k: None)

    class _Client:
        token_configured = True

    class _Page:
        frames: list = []

        def evaluate(self, _script: str):
            # hit 壳在，图未就绪 → hasBg=false（对照线上日志）
            return {
                "hit": True,
                "hasBg": False,
                "hasPiece": False,
                "hasDrag": False,
                "reason": "no-bg-in-root",
            }

    eval_count = {"n": 0}
    page = _Page()

    def counting_contexts(_page):
        eval_count["n"] += 1
        return [page]

    monkeypatch.setattr(human_gate, "_page_contexts", counting_contexts)
    monkeypatch.setattr(human_gate, "_click_captcha_refresh", lambda *_a, **_k: False)
    monkeypatch.setattr(
        "common.envload.load_envs", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        "common.jfbym.JfbymClient", lambda *a, **k: _Client()
    )
    monkeypatch.setattr(
        "common.captcha.slider_double.human_drag",
        lambda *a, **k: None,
    )

    assert solve_captcha_with_jfbym(page, stage="登录") is False
    # 每次 attempt 至少 evaluate 一轮上下文
    assert eval_count["n"] >= 3


def test_ensure_tries_jfbym_before_human(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        human_gate, "page_shows_captcha", lambda page: (True, "selector:#captcha")
    )
    monkeypatch.setattr(
        human_gate, "solve_captcha_with_jfbym", lambda page, stage="": True
    )

    def _boom(**kwargs):  # 云码已过就不该再等人工
        raise AssertionError("should not wait for human")

    monkeypatch.setattr(human_gate, "wait_for_human_captcha", _boom)
    ensure_page_no_captcha(object(), stage="登录发送验证码")


def test_ensure_falls_back_to_human(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        human_gate, "page_shows_captcha", lambda page: (True, "selector:#captcha")
    )
    monkeypatch.setattr(
        human_gate, "solve_captcha_with_jfbym", lambda page, stage="": False
    )
    calls: list[str] = []
    monkeypatch.setattr(
        human_gate,
        "wait_for_human_captcha",
        lambda **kwargs: calls.append(kwargs.get("reason", "")),
    )
    ensure_page_no_captcha(object(), stage="登录发送验证码")
    assert calls and "登录发送验证码" in calls[0]


def test_wait_clears_when_page_ok(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_CAPTCHA_WAIT", "1")
    monkeypatch.setenv("DOUDIAN_CAPTCHA_WAIT_SECONDS", "5")
    monkeypatch.setenv("DOUDIAN_CAPTCHA_POLL_SECONDS", "0.05")
    page = _FakePage(
        [
            {"hit": True, "via": "selector:#captcha"},
            {"hit": True, "via": "selector:#captcha"},
            {"hit": False, "via": ""},
            {"hit": False, "via": ""},
        ]
    )
    wait_for_human_captcha(page=page, reason="假滑块")
