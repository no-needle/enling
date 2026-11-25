"""验证码检测与人工等待（不连浏览器）。"""

from __future__ import annotations

import pytest

from doudian.publish.human_gate import (
    CaptchaDetected,
    CaptchaWaitTimeout,
    looks_like_captcha_text,
    page_shows_captcha,
    wait_for_human_captcha,
)


def test_looks_like_captcha_text():
    assert looks_like_captcha_text("请完成滑块验证")
    assert looks_like_captcha_text("captcha required")
    assert not looks_like_captcha_text("类目不存在")


def test_page_shows_captcha_none():
    assert page_shows_captcha(None) == (False, "")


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
