# -*- coding: utf-8 -*-
"""抖店公共 ensure_login / switch_shop 入口（不连真浏览器）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from doudian.browser.auth import ensure_login, on_merchant_homepage, switch_shop


def test_logout_listens_for_sso_post_before_confirming_login_page():
    from doudian.browser.auth import logout

    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/ffa/mshop/homepage/index"
    entry = page.get_by_text.return_value
    entry.count.return_value = 1
    entry.is_visible.return_value = True
    page.get_by_role.return_value.filter.return_value.count.return_value = 0
    response = MagicMock()
    response.url = "https://fxg-sso.jinritemai.com/aff/logout/?aid=4272"
    response.request.method = "POST"
    response.ok = True
    page.expect_response.return_value.__enter__.return_value.value = response
    logout(page)
    predicate = page.expect_response.call_args.args[0]
    assert predicate(response)
    response.request.method = "GET"
    assert not predicate(response)
    entry.click.assert_called_once()
    page.wait_for_url.assert_called_once()
from doudian.browser.login import BrowserLoginError


def test_switch_shop_requires_name():
    with pytest.raises(BrowserLoginError, match="shop"):
        switch_shop(MagicMock(), "")


def test_switch_shop_delegates(monkeypatch: pytest.MonkeyPatch):
    called: dict = {}

    def fake_ensure(page: object, shop: str) -> dict:
        called["page"] = page
        called["shop"] = shop
        return {"ok": True, "switched": False, "shop": shop, "via": "already-on-target"}

    monkeypatch.setattr("doudian.browser.auth.ensure_target_shop", fake_ensure)
    page = MagicMock()
    got = switch_shop(page, "哇爱昶安母婴专卖店")
    assert got["ok"] is True
    assert called["shop"] == "哇爱昶安母婴专卖店"
    assert called["page"] is page


def test_ensure_login_requires_page():
    class _NoPage:
        page = None

    with pytest.raises(BrowserLoginError, match="page"):
        ensure_login(_NoPage())


def test_on_merchant_homepage_false_on_login_url():
    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/login/common"
    assert on_merchant_homepage(page, [{"name": "sessionid", "value": "x"}]) is False


def test_on_merchant_homepage_true_by_marker():
    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/ffa/mshop/homepage/index"
    loc = MagicMock()
    loc.is_visible.return_value = True
    page.locator.return_value.first = loc
    assert on_merchant_homepage(page, []) is True


def test_ensure_login_picks_shop_modal_before_phone(
    monkeypatch: pytest.MonkeyPatch,
):
    """打开后已在选店页：不走填手机号，直接 select_account_shop。"""
    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/login/common"
    calls: list[str] = []

    class _Browser:
        def __init__(self) -> None:
            self.page = page
            self.home_url = page.url
            self.user_data_dir = "/tmp/p"
            self._last_sync = None
            self._n = 0

        def collect_cookies(self):
            self._n += 1
            # 第二次起模拟选店后进主页
            if self._n >= 2:
                return [{"name": "sessionid", "value": "abc"}]
            return []

        def sync_session(self, session_path=None):
            return {"cookies": self.collect_cookies(), "token": "abc"}

    modal_checks = {"n": 0}

    def fake_modal(*_a, **_k):
        modal_checks["n"] += 1
        # 第一次命中选店弹窗；选完后不再出现
        return modal_checks["n"] == 1

    def fake_select(page_obj, shop):
        calls.append(shop)
        # 选店成功后页面会离开 /login，进入商家主页
        page.url = "https://fxg.jinritemai.com/ffa/mshop/homepage/index"
        return {
            "ok": True,
            "skipped": False,
            "switched": True,
            "mode": "process36",
            "matched": shop,
        }

    monkeypatch.setattr(
        "doudian.browser.auth.account_shop_modal_visible", fake_modal
    )
    monkeypatch.setattr("doudian.browser.auth.select_account_shop", fake_select)
    # 选店后靠 Cookie + 非登录 URL 判定已进主页（不再依赖 modal 调用次数）
    monkeypatch.setattr(
        "doudian.browser.auth.on_merchant_homepage",
        lambda page_obj, cookies, **k: bool(cookies)
        and "login" not in (getattr(page_obj, "url", "") or ""),
    )
    monkeypatch.setattr(
        "doudian.browser.auth.cookies_indicate_logged_in",
        lambda c: bool(c),
    )
    monkeypatch.setattr(
        "doudian.browser.auth.url_looks_like_login",
        lambda u: "login" in (u or ""),
    )
    monkeypatch.setattr(
        "doudian.browser.auth.switch_shop",
        lambda _p, shop: {"ok": True, "switched": False, "shop": shop},
    )

    # 若误进短信登录会爆
    def boom(*_a, **_k):
        raise AssertionError("不应进入 ensure_phone_sms_login")

    monkeypatch.setattr(
        "doudian.browser.phone_login.ensure_phone_sms_login", boom
    )

    got = ensure_login(
        _Browser(),
        shop="哇爱昶安母婴专卖店",
        navigate=False,
        timeout_sec=8,
        poll_sec=0.1,
    )
    assert calls == ["哇爱昶安母婴专卖店"]
    assert got["ok"] is True
    assert (got.get("phone_login") or {}).get("reason") == (
        "already-on-account-shop-modal"
    )


def test_ensure_login_homepage_branch_switches(
    monkeypatch: pytest.MonkeyPatch,
):
    """分支 2：已进主页 → 按任务 shop 切店。"""
    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/ffa/mshop/homepage/index"

    class _Browser:
        def __init__(self) -> None:
            self.page = page
            self.home_url = page.url
            self.user_data_dir = "/tmp/p"
            self._last_sync = None

        def collect_cookies(self):
            return [{"name": "sessionid", "value": "abc"}]

        def sync_session(self, session_path=None):
            return {"cookies": self.collect_cookies(), "token": "abc"}

    monkeypatch.setattr(
        "doudian.browser.auth.on_merchant_homepage",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        "doudian.browser.auth.switch_shop",
        lambda _page, shop: {"ok": True, "switched": True, "shop": shop},
    )
    got = ensure_login(
        _Browser(), shop="哇爱昶安母婴专卖店", navigate=False, timeout_sec=5
    )
    assert got["branch"] == "homepage"
    assert got["shop_switch"]["switched"] is True


def test_ensure_login_retries_when_phone_input_missing(
    monkeypatch: pytest.MonkeyPatch,
):
    """找不到手机号输入框时不得标 phone_login_done，应刷新重试。"""
    page = MagicMock()
    page.url = "https://fxg.jinritemai.com/login/common"
    attempts = {"n": 0}
    reloads = {"n": 0}

    class _Browser:
        def __init__(self) -> None:
            self.page = page
            self.home_url = page.url
            self.user_data_dir = "/tmp/p"
            self._last_sync = None

        def collect_cookies(self):
            # 第 3 轮起假装已登录进主页，结束循环
            if attempts["n"] >= 2:
                return [{"name": "sessionid", "value": "abc"}]
            return []

        def sync_session(self, session_path=None):
            return {"cookies": self.collect_cookies(), "token": "abc"}

    def fake_phone_login(*_a, **_k):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise BrowserLoginError(
                "未找到手机号输入框。请确认当前页是抖店登录（手机登录 Tab）。"
            )
        return {
            "attempted": True,
            "sent_code": True,
            "code_filled": True,
            "account_shop": {"switched": True, "mode": "process36"},
        }

    def fake_reload(**_k):
        reloads["n"] += 1

    page.reload.side_effect = fake_reload

    monkeypatch.setattr(
        "doudian.browser.auth.account_shop_modal_visible", lambda *a, **k: False
    )
    monkeypatch.setattr(
        "doudian.browser.auth.on_merchant_homepage",
        lambda *a, **k: attempts["n"] >= 2,
    )
    monkeypatch.setattr(
        "doudian.browser.auth.cookies_indicate_logged_in",
        lambda c: bool(c),
    )
    monkeypatch.setattr(
        "doudian.browser.auth.url_looks_like_login",
        lambda u: "login" in (u or ""),
    )
    monkeypatch.setattr(
        "doudian.browser.phone_login.phone_login_enabled",
        lambda **k: True,
    )
    monkeypatch.setattr(
        "doudian.browser.phone_login.login_form_visible",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        "doudian.browser.phone_login.login_controls_ready",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        "doudian.browser.phone_login.ensure_phone_sms_login",
        fake_phone_login,
    )
    monkeypatch.setattr(
        "doudian.browser.auth.switch_shop",
        lambda _p, shop: {"ok": True, "switched": False, "shop": shop},
    )

    got = ensure_login(
        _Browser(),
        shop="哇爱映辰婴童用品专卖店",
        phone="13097915714",
        navigate=False,
        timeout_sec=8,
        poll_sec=0.05,
    )
    assert attempts["n"] >= 2
    assert reloads["n"] >= 1
    assert got["ok"] is True


def test_package_exports_auth_api():
    import doudian

    assert callable(doudian.ensure_login)
    assert callable(doudian.switch_shop)
    assert callable(doudian.on_merchant_homepage)
