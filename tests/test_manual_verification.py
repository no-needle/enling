"""人工验证回归。用离线页面替身检查暂停行为，避免真实登录、短信和网络操作。"""

from unittest.mock import Mock  # 记录点击次数并模拟浏览器状态。
import pytest  # 参数化覆盖提交前、提交后两种情况。


@pytest.mark.parametrize("after_submit", [False, True])
def test_pdd_handoff_does_not_resubmit(monkeypatch, after_submit):
    from pdd import login

    click = Mock(side_effect=[None, "submit"])
    monkeypatch.setattr(login, "_try_click", click)
    monkeypatch.setattr(login, "_try_fill", Mock(return_value="field"))
    monkeypatch.setattr(login, "_captcha_input_selector", Mock(return_value=None))
    monkeypatch.setattr(login, "_find_slider_nodes", Mock(side_effect=[None, object()] if after_submit else [object()]))
    callback = Mock()
    result = login._apply_password_login(Mock(), account="sample", password="sample", captcha_solver=callback)
    assert result["manual_required"] and click.call_count == 1 + int(after_submit)
    callback.assert_not_called()


def test_pdd_verification_blocks_cached_sms(monkeypatch):
    from pdd.session import _shop_browser as shop

    page = Mock()
    monkeypatch.setattr(shop, "_official_login", lambda _: True)
    monkeypatch.setattr(shop, "_slider_visible", lambda _: True)
    monkeypatch.setenv("PDD_LOGIN_AUTO_SMS", "1")
    assert not shop._auto_sms(page, Mock())
    page.locator.assert_not_called()


def test_doudian_handoff_or_stop(monkeypatch):
    from doudian.publish import human_gate as gate

    monkeypatch.setattr(gate, "page_shows_captcha", lambda _: (True, "sample"))
    monkeypatch.setenv("DOUDIAN_CAPTCHA_WAIT", "0")
    with pytest.raises(gate.CaptchaDetected):
        gate.ensure_page_no_captcha(object())
    wait = Mock()
    monkeypatch.setattr(gate, "wait_for_human_captcha", wait)
    gate.ensure_page_no_captcha(object())
    wait.assert_called_once()
