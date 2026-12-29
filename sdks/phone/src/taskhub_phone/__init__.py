# -*- coding: utf-8 -*-
"""蜂鸟云号接码公共包（https://fnyunhao.com SMS 列表）。

按手机号查 ``/kuka-pro/web/sms/page``，**只取最新一条**，再从 ``content``
抽出验证码。凭据来自 ``FNYUNHAO_TOKEN`` 或本地 ``.fnyunhao_token``；
失效时用 ``ensure_token()``：CDP 过腾讯验证码 → MySQL 抽登录短信 → 换票。

与 ``taskhub_sms``（MySQL 接码表）并列：本包走蜂鸟 HTTP 查业务号短信；
**登录换票**的短信仍走 MySQL（默认 ``19179655345``）。

用法::

    from taskhub_phone import ensure_token, wait_sms_code, fetch_latest_sms

    ensure_token()  # 探活；失效则打开登录页等人过验证码
    code = wait_sms_code("130xxxxxxxx")
"""

from .auth import (
    capture_get_code_via_cdp,
    ensure_token,
    login_with_sms_code,
    probe_token,
    refresh_token_via_cdp,
    request_login_sms,
)
from .client import (
    FnyunhaoClient,
    FnyunhaoError,
    fetch_latest_sms,
    wait_sms_code,
)
from .config import (
    FnyunhaoConfigError,
    load_fnyunhao_config,
    mask_token,
    require_token,
    resolve_login_mobile,
)
from .token_store import read_token_file, resolve_token, write_token_file
from taskhub_sms import extract_sms_code

__all__ = [
    "FnyunhaoClient",
    "FnyunhaoConfigError",
    "FnyunhaoError",
    "capture_get_code_via_cdp",
    "ensure_token",
    "extract_sms_code",
    "fetch_latest_sms",
    "load_fnyunhao_config",
    "login_with_sms_code",
    "mask_token",
    "probe_token",
    "read_token_file",
    "refresh_token_via_cdp",
    "request_login_sms",
    "require_token",
    "resolve_login_mobile",
    "resolve_token",
    "wait_sms_code",
    "write_token_file",
]
