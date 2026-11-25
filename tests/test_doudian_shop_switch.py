# -*- coding: utf-8 -*-
"""店铺名解析与匹配 / process36 无弹窗跳过（不连真浏览器）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from doudian.browser.login import BrowserLoginError
from doudian.browser.shop_switch import (
    resolve_shop_name,
    select_account_shop,
    shop_name_matches,
)


def test_resolve_shop_from_task_shape():
    task = {
        "shop": "哇爱昶安母婴专卖店",
        "payload": {"销售店铺": "其它店"},
    }
    assert resolve_shop_name(task["shop"], task["payload"]) == "哇爱昶安母婴专卖店"


def test_resolve_shop_from_销售店铺():
    product = {"销售店铺": "哇爱昶安母婴专卖店", "链接编号": "L1"}
    assert resolve_shop_name(None, product) == "哇爱昶安母婴专卖店"


def test_resolve_shop_from_feishu_link_field():
    product = {
        "销售店铺": [
            {
                "text": "哇爱昶安母婴专卖店",
                "text_arr": ["哇爱昶安母婴专卖店"],
                "type": "text",
            }
        ]
    }
    assert resolve_shop_name(product) == "哇爱昶安母婴专卖店"


def test_shop_name_matches_substring():
    assert shop_name_matches("哇爱昶安母婴专卖店", "哇爱昶安母婴专卖店")
    assert shop_name_matches("当前：哇爱昶安母婴专卖店", "哇爱昶安母婴专卖店")
    assert not shop_name_matches("哇爱官方旗舰店", "哇爱昶安母婴专卖店")


def test_resolve_env_fallback(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DOUDIAN_PUBLISH_SHOP", "环境店铺")
    assert resolve_shop_name(None, None) == "环境店铺"


def test_select_account_shop_requires_name():
    with pytest.raises(BrowserLoginError, match="未指定目标店铺"):
        select_account_shop(MagicMock(), "")


def test_select_account_shop_skips_without_modal(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "doudian.browser.shop_switch.account_shop_modal_visible",
        lambda *a, **k: False,
    )
    page = MagicMock()
    got = select_account_shop(page, "哇爱昶安母婴专卖店", timeout_ms=100)
    assert got["skipped"] is True
    assert got["mode"] == "process36"
