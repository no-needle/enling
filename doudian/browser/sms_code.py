# -*- coding: utf-8 -*-
"""抖店侧接码入口（兼容旧 import）。

实现已迁到公共包 ``common.sms``，供抖店 / 其他平台登录复用。
本模块仅再导出，新代码请优先::

    from common.sms import wait_sms_code, extract_sms_code, SmsCodeError
"""

from __future__ import annotations

from common.sms import (
    DEFAULT_SMS_TABLE,
    SmsCodeError,
    extract_sms_code,
    fetch_latest_sms_row,
    probe_sms_db,
    wait_sms_code,
)

__all__ = [
    "DEFAULT_SMS_TABLE",
    "SmsCodeError",
    "extract_sms_code",
    "fetch_latest_sms_row",
    "probe_sms_db",
    "wait_sms_code",
]
