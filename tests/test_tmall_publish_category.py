"""类目页导航：goto 目标与掉登录校验（纯 mock，不打真站）。"""

import pytest

from tmall.publish.category_page import (
    DEFAULT_CATEGORY_PAGE_URL,
    PublishError,
    open_category_page,
    resolve_category_page_url,
)


class _FakePage:
    def __init__(self, final_url: str):
        self.url = final_url
        self.goto_calls: list[tuple[str, dict]] = []

    def goto(self, url, **kwargs):
        self.goto_calls.append((url, kwargs))
        self.url = url if "login" not in self.url else self.url


def test_resolve_default_and_env(monkeypatch):
    monkeypatch.delenv("TMALL_CATEGORY_PAGE_URL", raising=False)
    assert resolve_category_page_url() == DEFAULT_CATEGORY_PAGE_URL
    monkeypatch.setenv("TMALL_CATEGORY_PAGE_URL", "https://example.test/cat")
    assert resolve_category_page_url() == "https://example.test/cat"
    assert resolve_category_page_url("https://explicit/x") == "https://explicit/x"


def test_open_category_page_success():
    page = _FakePage(DEFAULT_CATEGORY_PAGE_URL)
    out = open_category_page(page)
    assert out == {"ok": True, "url": DEFAULT_CATEGORY_PAGE_URL}
    assert page.goto_calls[0][0] == DEFAULT_CATEGORY_PAGE_URL


def test_open_category_page_rejects_login_redirect():
    page = _FakePage("https://login.taobao.com/member/login.jhtml")

    def goto(url, **kwargs):
        page.goto_calls.append((url, kwargs))
        # 模拟跳登录
        page.url = "https://login.taobao.com/member/login.jhtml"

    page.goto = goto  # type: ignore[method-assign]
    with pytest.raises(PublishError, match="登录"):
        open_category_page(page)


def test_open_category_page_rejects_wrong_host():
    page = _FakePage("https://myseller.taobao.com/home.htm")

    def goto(url, **kwargs):
        page.goto_calls.append((url, kwargs))
        page.url = "https://myseller.taobao.com/home.htm"

    page.goto = goto  # type: ignore[method-assign]
    with pytest.raises(PublishError, match="sell.publish.tmall.com"):
        open_category_page(page)
