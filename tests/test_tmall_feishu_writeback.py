# -*- coding: utf-8 -*-
"""天猫飞书回写：状态 / 商品链接。"""

from tmall.publish.feishu_writeback import item_detail_url, write_publish_result


def test_item_detail_url():
    assert item_detail_url("123") == "https://detail.tmall.com/item.htm?id=123"
    assert item_detail_url(None) is None


def test_write_publish_result_formal_success(monkeypatch):
    calls = {}

    class FakeLoader:
        def update_publish_status(self, rid, **kwargs):
            calls["rid"] = rid
            calls.update(kwargs)

    out = write_publish_result(
        "rec1",
        ok=True,
        item_id="1100",
        submit_mode="formal",
        loader=FakeLoader(),
    )
    assert out["ok"] is True
    assert out["status"] == "已上架"
    assert calls["rid"] == "rec1"
    assert calls["status"] == "已上架"
    assert calls["product_id"] == "1100"
    assert "detail.tmall.com" in (calls.get("product_link") or "")


def test_write_publish_result_skip_without_record():
    out = write_publish_result("", ok=True, item_id="1", submit_mode="formal")
    assert out["ok"] is False
    assert "record_id" in out["warning"]
