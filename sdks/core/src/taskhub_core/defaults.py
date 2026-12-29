# -*- coding: utf-8 -*-
"""全应用共享默认值（CDP 等）。

约定
----
- 任务 JSON / payload 未写 ``cdp_url`` 时，按环境变量再回落默认地址
- 环境变量优先级：``CHROME_CDP`` > 各业务 ``*_CHROME_CDP`` > ``BROWSER_CDP``
- 最终默认：``http://127.0.0.1:9222``（本机调试 Chrome）
"""

from __future__ import annotations

# os：读公共 / 业务 CDP 环境变量。
import os

DEFAULT_CDP_URL = "http://127.0.0.1:9222"

_CDP_ENV_KEYS = (
    "CHROME_CDP",
    "FNYUNHAO_CHROME_CDP",
    "DOUDIAN_CHROME_CDP",
    "BIANJIE_CHROME_CDP",
    "KWAIXIAODIAN_CHROME_CDP",
    "TMALL_CHROME_CDP",
    "BROWSER_CDP",
)


def resolve_cdp_url(*candidates: str | None, default: str = DEFAULT_CDP_URL) -> str:
    """解析 CDP 地址：显式参数 → 环境变量 → 全局默认。"""
    for raw in candidates:
        text = (raw or "").strip()
        if text:
            return text
    for key in _CDP_ENV_KEYS:
        text = (os.getenv(key) or "").strip()
        if text:
            return text
    return (default or DEFAULT_CDP_URL).strip() or DEFAULT_CDP_URL
