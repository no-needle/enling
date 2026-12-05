# -*- coding: utf-8 -*-
"""调度任务：按飞书销售店铺检测、恢复并保存拼多多会话。

逻辑全在 ``pdd.session.refresh``（手动 CLI ``python -m pdd session refresh``
用的是同一份实现）；本文件只做两件事：

1. 把刷新器挂成 ``JOB_NAME = pdd_session_refresh`` 的可调度任务；
2. 保留 ``_refresh`` / ``_refresh_lock`` 等名字的再导出，让已有测试与调用方
   （``tests/test_pdd_session_refresh.py``）不用跟着改 import。

为什么不再在这里写实现：同一段「锁 → 采集 → 验真 → 落盘」如果 CLI 和调度各写一份，
两边就会慢慢分叉，出现「手动刷是好的、队列刷是坏的」这种最难查的问题。
"""

from pdd.session.refresh import (  # noqa: F401 — 再导出，保持旧 import 路径可用
    _binding,
    _execute,
    _refresh,
    _refresh_lock,
    _summary,
    refresh_all,
    refresh_shop,
)

from .registry import register

JOB_NAME = "pdd_session_refresh"


def run(payload):
    """调度协议只接受店铺名称；账号别名仅在内部传递给同店上架。"""
    result, _ = _execute((payload or {}).get("shop"))
    return result


register(JOB_NAME, run, replace=True)
