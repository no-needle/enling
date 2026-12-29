# -*- coding: utf-8 -*-
"""天猫登录纯 NC「向右滑动验证」：人工验证与通过判定。"""

from __future__ import annotations

from tmall.browser import slider_captcha as sc


def test_pure_nc_texts_cover_slide_to_verify():
    assert "向右滑动验证" in sc.CAPTCHA_TEXTS
    assert "向右滑动验证" in sc.PURE_NC_TEXTS
    assert "验证通过" in sc.PASS_TEXTS


def test_manual_verification_blocks_login(monkeypatch):
    """只暂停并提示人工操作，不能把检测到控件当成验证成功。"""
    import pytest  # 校验阻断异常与操作提示。

    monkeypatch.setattr(sc, "captcha_actionable", lambda page: True)
    with pytest.raises(sc.TmallSliderError, match="人工"):
        sc.ensure_login_no_captcha(object(), wait_appear_sec=0)
    monkeypatch.setattr(sc, "captcha_actionable", lambda page: False)
    sc.ensure_login_no_captcha(object(), wait_appear_sec=0)


def test_captcha_actionable_false_when_passed(monkeypatch):
    monkeypatch.setattr(sc, "_nc_already_passed", lambda _p: True)
    assert sc.captcha_actionable(object()) is False
