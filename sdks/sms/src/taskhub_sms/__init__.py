# -*- coding: utf-8 -*-
"""短信验证码接码公共包（MySQL ``sms_verification_code`` 轮询）。

多业务登录（抖店 / 快手 / 天猫等）共用同一套「发短信 → 查库抽码」流程。
凭据用当前应用的 ``.env`` 的 ``MYSQL_*``；轮询参数可用公共 ``SMS_*``
（兼容业务侧 ``DOUDIAN_SMS_*`` 等旧变量）。

用法::

    from taskhub_sms import wait_sms_code, extract_sms_code, SmsCodeError

    code = wait_sms_code("191xxxxxxxx")  # 默认轮询；超时返回空串
    # 或只查一次：
    # from taskhub_sms import fetch_latest_sms_row, extract_sms_code

企业验证渠道使用 VerificationClient，不能将渠道状态当作平台的登录凭证。
"""

from .client import VerificationClient
from .code import (
    DEFAULT_SMS_TABLE,
    SmsCodeError,
    extract_sms_code,
    fetch_latest_sms_row,
    probe_sms_db,
    wait_sms_code,
)

__all__ = [
    "VerificationClient",
    "DEFAULT_SMS_TABLE",
    "SmsCodeError",
    "extract_sms_code",
    "fetch_latest_sms_row",
    "probe_sms_db",
    "wait_sms_code",
]
