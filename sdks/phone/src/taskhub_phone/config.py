# -*- coding: utf-8 -*-
"""蜂鸟云号（fnyunhao.com）连接配置：只从环境变量 / 本地文件读 JWT，禁止写进仓库。

环境变量
--------
- ``FNYUNHAO_TOKEN``：浏览器请求头里的 ``token``（JWT）；也可由本地
  ``.fnyunhao_token`` 提供（见 ``token_store``）
- ``FNYUNHAO_BASE_URL``：可选，默认 ``https://fnyunhao.com``
- ``FNYUNHAO_TIMEOUT_SEC``：HTTP 超时秒数，默认 ``20``
- ``FNYUNHAO_POLL_ATTEMPTS``：轮询次数，默认 ``10``
- ``FNYUNHAO_POLL_INTERVAL_SEC``：轮询间隔秒，默认 ``6``
- ``FNYUNHAO_LOOKBACK_SECONDS``：可选；丢弃早于「现在 − N 秒」的短信，默认 ``300``
- ``FNYUNHAO_LOGIN_MOBILE``：换票登录手机号，默认 ``19179655345``
- ``FNYUNHAO_CHROME_CDP`` / ``CHROME_CDP``：CDP 过腾讯验证码

知识点
------
- 抓包接口：``GET /kuka-pro/web/sms/page``，Header ``token``
- 成功 ``code == 200``；列表在 ``data.rows``，本包只取最新一条
- Token 失效常见 ``code=50004``，走 ``auth.ensure_token`` 换票
"""

from __future__ import annotations

# os：读 FNYUNHAO_*。常用 API：os.getenv("KEY", "默认")。
import os

# typing：配置字典标注。
from typing import Any

DEFAULT_BASE_URL = "https://fnyunhao.com"
DEFAULT_TIMEOUT_SEC = 20.0
DEFAULT_POLL_ATTEMPTS = 10
DEFAULT_POLL_INTERVAL_SEC = 6.0
DEFAULT_LOOKBACK_SECONDS = 300.0
# 登录换票默认手机号（短信走 taskhub_sms MySQL，不走蜂鸟列表）。
DEFAULT_LOGIN_MOBILE = "19179655345"


class FnyunhaoConfigError(ValueError):
    """缺少或无效的蜂鸟云号配置。"""


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise FnyunhaoConfigError(f"{name} 无效: {raw!r}") from exc


def _env_int(name: str, default: int) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return int(float(raw))
    except ValueError as exc:
        raise FnyunhaoConfigError(f"{name} 无效: {raw!r}") from exc


def resolve_login_mobile(explicit: str | None = None) -> str:
    """登录换票手机号：显式 → ``FNYUNHAO_LOGIN_MOBILE`` → 默认。"""
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    return (
        (os.getenv("FNYUNHAO_LOGIN_MOBILE") or "").strip() or DEFAULT_LOGIN_MOBILE
    )


def load_fnyunhao_config(
    *,
    token: str | None = None,
    base_url: str | None = None,
    timeout_sec: float | None = None,
    poll_attempts: int | None = None,
    poll_interval_sec: float | None = None,
    lookback_seconds: float | None = None,
    login_mobile: str | None = None,
) -> dict[str, Any]:
    """组装客户端配置。显式参数优先于环境变量 / 本地 token 文件。

    ``token`` 允许为空时仍返回配置（探测「是否已配置」）；真正发请求前再
    ``require_token`` 或 ``ensure_token``。
    """
    # 延迟导入避免 config ↔ token_store 循环
    from .token_store import resolve_token

    tok = resolve_token(explicit=token)
    base = (
        base_url
        if base_url is not None
        else (os.getenv("FNYUNHAO_BASE_URL") or DEFAULT_BASE_URL)
    ).strip().rstrip("/") or DEFAULT_BASE_URL

    timeout = (
        float(timeout_sec)
        if timeout_sec is not None
        else _env_float("FNYUNHAO_TIMEOUT_SEC", DEFAULT_TIMEOUT_SEC)
    )
    if timeout <= 0:
        raise FnyunhaoConfigError("FNYUNHAO_TIMEOUT_SEC 必须为正数")

    attempts = (
        int(poll_attempts)
        if poll_attempts is not None
        else _env_int("FNYUNHAO_POLL_ATTEMPTS", DEFAULT_POLL_ATTEMPTS)
    )
    interval = (
        float(poll_interval_sec)
        if poll_interval_sec is not None
        else _env_float("FNYUNHAO_POLL_INTERVAL_SEC", DEFAULT_POLL_INTERVAL_SEC)
    )
    lookback = (
        float(lookback_seconds)
        if lookback_seconds is not None
        else _env_float("FNYUNHAO_LOOKBACK_SECONDS", DEFAULT_LOOKBACK_SECONDS)
    )

    return {
        "token": tok,
        "base_url": base,
        "timeout_sec": timeout,
        "poll_attempts": max(1, attempts),
        "poll_interval_sec": max(0.5, interval),
        "lookback_seconds": max(0.0, lookback),
        "login_mobile": resolve_login_mobile(login_mobile),
    }


def require_token(cfg: dict[str, Any] | None = None) -> str:
    """取出非空 JWT；否则抛 ``FnyunhaoConfigError``。"""
    data = cfg if cfg is not None else load_fnyunhao_config()
    tok = str(data.get("token") or "").strip()
    if not tok:
        raise FnyunhaoConfigError(
            "缺少蜂鸟云号 token。请在当前应用的 .env 设置 FNYUNHAO_TOKEN，"
            "或调用 taskhub_phone.ensure_token() 经 CDP 登录换票。"
        )
    return tok


def mask_token(token: str | None) -> str:
    """日志脱敏：只留前后缀，禁止整段 JWT 打印。"""
    tok = str(token or "").strip()
    if not tok:
        return ""
    if len(tok) > 12:
        return f"{tok[:4]}…{tok[-4:]}"
    return "***"
