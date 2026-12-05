# -*- coding: utf-8 -*-
"""天猫登录滑块：距离换算、拼接尺寸、登录门触发 / 失败语义。"""

import cv2
import numpy as np
import pytest

from tmall.browser import phone_login as pl
from tmall.browser.phone_login import (
    CODE,
    FRAME,
    LOGIN_URL,
    PHONE,
    BrowserLoginError,
    ensure_phone_sms_login,
)
from tmall.browser.slider_captcha import (
    TmallSliderError,
    distance_to_drag_px,
    ensure_login_no_captcha,
    join_tip_and_background,
)


def _png(h: int, w: int, color=(40, 80, 120)) -> bytes:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:] = color
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf)


def test_distance_to_drag_px_matches_yingdao_formula():
    # (100 - 24 - 10) / 320 * 320 = 66
    assert distance_to_drag_px(100, background_css_width=320) == pytest.approx(66.0)
    # 页面底图更宽时按比例放大
    assert distance_to_drag_px(100, background_css_width=640) == pytest.approx(132.0)


def test_join_tip_and_background_size():
    tip = _png(30, 100, (1, 2, 3))
    bg = _png(180, 320, (4, 5, 6))
    joined = join_tip_and_background(tip, bg, gap=11)
    arr = cv2.imdecode(np.frombuffer(joined, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert arr is not None
    assert arr.shape[0] == 30 + 11 + 180
    assert arr.shape[1] == 320


class _CaptchaLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.first = self

    def is_visible(self):
        # 可操作人机：拖动手柄 / 拼图层 / 拖动文案；裸 nocaptcha 不算。
        if not self.page.show_captcha:
            return False
        keys = (
            "nc_1_n1z", "btn_slide", "slider-btn", "slide-btn",
            "baxia-dialog", "punish", "tcaptcha", "拖动滑块", "请按住滑块",
        )
        return any(k in self.selector for k in keys)

    def click(self, *, timeout=0):
        return None

    def bounding_box(self):
        return {"x": 10, "y": 10, "width": 320, "height": 180}

    def screenshot(self, *, type="png"):
        return _png(180, 320)


class _CaptchaPage:
    def __init__(self, *, show_captcha=False):
        self.show_captcha = show_captcha
        self.url = "https://login.taobao.com/login"
        self._handlers = []

    def locator(self, selector):
        return _CaptchaLocator(self, selector)

    def frame_locator(self, selector):
        return self

    def get_by_text(self, name, *, exact=False):
        return _CaptchaLocator(self, name)

    def wait_for_timeout(self, ms):
        return None

    def on(self, event, handler):
        self._handlers.append((event, handler))

    def remove_listener(self, event, handler):
        self._handlers = [h for h in self._handlers if h != (event, handler)]


def test_ensure_login_no_captcha_noop_when_absent(monkeypatch):
    monkeypatch.setenv("TMALL_SLIDER_WAIT_SEC", "0")
    page = _CaptchaPage(show_captcha=False)
    ensure_login_no_captcha(page, stage="单测")


def test_nocaptcha_shell_alone_does_not_block(monkeypatch):
    """登录页常驻 #nocaptcha 壳不应当成必须过的滑块。"""
    monkeypatch.setenv("TMALL_SLIDER_WAIT_SEC", "0")

    class _ShellOnly:
        url = "https://login.taobao.com/login"

        def locator(self, selector):
            class L:
                first = None

                def __init__(self):
                    self.first = self

                def is_visible(self):
                    return "nocaptcha" in selector or "nc-container" in selector

            return L()

        def frame_locator(self, selector):
            return self

        def get_by_text(self, name, *, exact=False):
            return self.locator(name)

        def wait_for_timeout(self, ms):
            return None

    ensure_login_no_captcha(_ShellOnly(), stage="壳误检")


def test_ensure_login_fails_when_ali_solver_returns_false(monkeypatch):
    monkeypatch.setenv("TMALL_SLIDER_WAIT_SEC", "0")
    page = _CaptchaPage(show_captcha=True)
    monkeypatch.setattr(
        "tmall.browser.slider_captcha.solve_ali_slider_with_jfbym",
        lambda *a, **k: False,
    )
    monkeypatch.setattr(
        "tmall.browser.slider_captcha._tencent_iframe_visible",
        lambda *a, **k: False,
    )
    with pytest.raises(TmallSliderError, match="阿里滑块"):
        ensure_login_no_captcha(page, stage="单测失败")


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector
        self.first = self

    def is_visible(self):
        captcha_keys = (
            "nocaptcha", "captcha", "baxia", "punish", "tcaptcha",
            "nc_1_n1z", "btn_slide", "slider-btn", "slide-btn",
            "请完成验证", "拖动滑块", "安全验证", "点击按钮开始验证",
            "请按住滑块", "向右拖动", "拖动完成上方拼图",
        )
        if any(k in self.selector for k in captcha_keys):
            return False
        on_login = self.page.url.endswith("/login")
        if self.selector == FRAME:
            return on_login
        return on_login

    def click(self, *, timeout):
        self.page.actions.append(self.selector)
        sel = self.selector
        if sel == "登录" or "fm-submit" in sel or (
            "sms-login" in sel and "tab" not in sel
        ):
            self.page.url = LOGIN_URL

    def fill(self, text, *, timeout):
        self.page.actions.append((self.selector, text))


class FakePage:
    def __init__(self, url):
        self.url = url
        self.actions = []
        self.waited = 0
        self.slider_stages = []

    def goto(self, url, **kwargs):
        self.url = "https://login.taobao.com/login"

    def frame_locator(self, selector):
        return self

    def locator(self, selector):
        return FakeLocator(self, selector)

    def get_by_text(self, name, *, exact=False):
        return self.locator(name)

    def get_by_role(self, role, *, name, exact=False):
        return self.locator(name)

    def wait_for_timeout(self, ms):
        self.waited += int(ms)

    def bring_to_front(self):
        return None


def test_phone_login_calls_slider_gate_twice(monkeypatch):
    """发码后 + 登录后各调一次人机门。"""
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    monkeypatch.setenv("TMALL_SLIDER_WAIT_SEC", "0")
    page = FakePage("https://login.taobao.com/login")
    stages: list[str] = []

    def fake_gate(p, *, stage):
        stages.append(stage)

    monkeypatch.setattr(pl, "_maybe_handle_slider", fake_gate)

    assert ensure_phone_sms_login(
        page, phone="13900000001", wait_sms_code=lambda *_a, **_k: "123456", timeout_sec=30,
    )["ok"] is True
    assert stages == ["千牛登录发送验证码", "千牛登录提交"]
    assert (PHONE, "13900000001") in page.actions
    assert "获取验证码" in page.actions
    assert (CODE, "123456") in page.actions
    assert any(
        a == "登录" or (isinstance(a, str) and "fm-submit" in a)
        for a in page.actions
    )


def test_phone_login_slider_failure_raises(monkeypatch):
    monkeypatch.delenv("TMALL_LOGIN_URL", raising=False)
    monkeypatch.setenv("TMALL_SLIDER_WAIT_SEC", "0")
    page = FakePage("https://login.taobao.com/login")

    def boom(p, *, stage):
        raise BrowserLoginError(f"{stage}：阿里滑块云码处理失败")

    monkeypatch.setattr(pl, "_maybe_handle_slider", boom)
    with pytest.raises(BrowserLoginError, match="阿里滑块"):
        ensure_phone_sms_login(
            page, phone="13900000001", wait_sms_code=lambda *_a, **_k: "123456", timeout_sec=30,
        )
