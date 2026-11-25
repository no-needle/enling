# -*- coding: utf-8 -*-
"""取任务 → 按 record_id 查飞书构建上架参数（不连飞书/网关）。"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from doudian.publish.feishu.load import (
    FeishuLoadError,
    build_task_params_from_queue_task,
)


def test_build_requires_record_id():
    with pytest.raises(FeishuLoadError, match="record_id"):
        build_task_params_from_queue_task(
            {"task_id": "t1", "link_no": "L1", "shop": "店"}
        )


def test_build_uses_load_product_for_publish():
    """主路径：record_id → load_product_for_publish（影刀 process70）。"""
    loader = MagicMock()
    loader.load_product_for_publish.return_value = {
        "链接编号": "LBLJ_FROM_FEISHU",
        "销售店铺": "哇爱昶安母婴专卖店",
        "销售产品": "本色刀纸",
        "记录id": "recABC",
        "上架状态": "待上架",
        "上架属性": {"品牌": "哇爱"},
        "规格模板_list": {"SKU1": {"价格": 10}},
    }

    task = {
        "task_id": "1795587405384-0",
        "link_no": "LBLJ2026112519194",
        "record_id": "recABC",
        "channel": "抖音",
        "shop": "哇爱昶安母婴专卖店",
        "status": "执行中",
        "consumer": "doudian-test",
    }
    got = build_task_params_from_queue_task(task, loader=loader)
    loader.load_product_for_publish.assert_called_once_with(
        "recABC", spec_code_map=None, enable_code=False
    )
    # 飞书正文为准
    assert got["链接编号"] == "LBLJ_FROM_FEISHU"
    assert got["销售产品"] == "本色刀纸"
    assert got["上架属性"]["品牌"] == "哇爱"
    assert "SKU1" in got["规格模板_list"]
    assert got["_queue"]["task_id"] == "1795587405384-0"
    assert got["_queue"]["record_id"] == "recABC"


def test_queue_link_fills_when_feishu_missing():
    loader = MagicMock()
    loader.load_product_for_publish.return_value = {
        "链接编号": None,
        "销售店铺": "",
        "记录id": "rec1",
        "上架属性": {},
        "规格模板_list": {},
    }
    task = {
        "record_id": "rec1",
        "link_no": "LBLJ_Q",
        "shop": "队列店",
        "task_id": "tid",
    }
    got = build_task_params_from_queue_task(task, loader=loader)
    assert got["链接编号"] == "LBLJ_Q"
    assert got["销售店铺"] == "队列店"
