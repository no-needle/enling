# -*- coding: utf-8 -*-
"""抖店 sms_code 兼容再导出（实现在 common.sms）。"""

from __future__ import annotations

from doudian.browser import sms_code as doudian_sms
from common import sms as common_sms


def test_doudian_reexports_common_sms():
    assert doudian_sms.wait_sms_code is common_sms.wait_sms_code
    assert doudian_sms.extract_sms_code is common_sms.extract_sms_code
    assert doudian_sms.SmsCodeError is common_sms.SmsCodeError
