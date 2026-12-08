"""验证天猫浏览器复用和标签去重，不启动真实 Chrome。"""

# SimpleNamespace 用现有属性模拟 CDP 页面。
from types import SimpleNamespace

from tmall.browser.runtime import _select_tmall_page


def test_reuse_workbench_and_close_duplicate_tmall_tab():
    closed = []
    workbench = SimpleNamespace(url="https://myseller.taobao.com/", is_closed=lambda: False)
    publish = SimpleNamespace(url="https://sell.publish.tmall.com/", is_closed=lambda: False,
                              close=lambda: closed.append("publish"))
    other = SimpleNamespace(url="https://fxg.jinritemai.com/", is_closed=lambda: False)
    assert _select_tmall_page(SimpleNamespace(pages=[other, publish, workbench])) is workbench
    assert closed == ["publish"]


def test_reuse_empty_tab_before_opening_new_page():
    blank = SimpleNamespace(url="about:blank", is_closed=lambda: False)
    assert _select_tmall_page(SimpleNamespace(pages=[blank])) is blank
    assert _select_tmall_page(SimpleNamespace(pages=[], new_page=lambda: blank)) is blank
