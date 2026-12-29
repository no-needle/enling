# -*- coding: utf-8 -*-
"""抖店登录短信接码：默认 MySQL，可选蜂鸟云号。

职责
----
- 兼容再导出 ``taskhub_sms``（旧 ``from doudian.browser.sms_code import ...``）
- 解析 ``DOUDIAN_SMS_PROVIDER``（``mysql`` | ``fnyunhao``，默认查库）
- 蜂鸟路径：业务侧按「点击发送验证码时刻之后最早一条」筛行，再交给
  ``taskhub_phone.wait_sms_code`` 抽码（**不**改 common 公共签名）

知识点
------
- 蜂鸟换票短信仍走 MySQL（``ensure_token`` 内置）；本模块只决定**业务验证码**来源
- 接口 ``time`` 与本机 ``sent_at`` 均按 naive datetime 比较（与
  ``taskhub_phone.client._parse_sms_time`` 口径一致，此处自包含解析避免依赖私有符号）

标准库 / 第三方
--------------
"""

from __future__ import annotations

# datetime / timedelta：sent_at 与短信 time 比较；mysql 宽查窗 = sent_at − 1 分钟。
from datetime import datetime, timedelta

# logging 走 taskhub_core.runlog；os 读 DOUDIAN_SMS_PROVIDER。
import os

# typing：rows / client / 可选参数。
from typing import Any, Callable

from taskhub_core.runlog import get_logger
from taskhub_sms import (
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
    "resolve_sms_provider",
    "pick_earliest_sms_after",
    "fetch_fnyunhao_row_after",
    "wait_login_sms_code",
]

_PROVIDER_MYSQL = "mysql"
_PROVIDER_FNYUNHAO = "fnyunhao"


def resolve_sms_provider(raw: str | None = None) -> str:
    """规范化接码来源：显式参数 > ``DOUDIAN_SMS_PROVIDER`` > ``mysql``。

    未知值降级为 ``mysql`` 并打 warning，避免静默切到未实现通道。
    """
    log = get_logger("doudian.browser.sms_code")
    text = (raw if raw is not None else os.getenv("DOUDIAN_SMS_PROVIDER") or "").strip()
    key = text.lower()
    if not key:
        return _PROVIDER_MYSQL
    if key in (_PROVIDER_MYSQL, "db", "database", "sql"):
        return _PROVIDER_MYSQL
    if key in (_PROVIDER_FNYUNHAO, "fn", "fengniao", "蜂鸟", "蜂鸟云号"):
        return _PROVIDER_FNYUNHAO
    log.warning(
        "步骤:未知 DOUDIAN_SMS_PROVIDER=%r，降级为 mysql",
        text,
    )
    return _PROVIDER_MYSQL


def _parse_sms_time(raw: str | None) -> datetime | None:
    """解析蜂鸟短信 ``time``（如 ``2026-11-25 17:59:20``）；失败返回 ``None``。"""
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def pick_earliest_sms_after(
    rows: list[Any],
    sent_at: datetime,
) -> dict[str, Any] | None:
    """从短信行列表中取 ``time >= sent_at`` 的**最早**一条。

    无法解析 ``time`` 的行跳过；时间并列时取较小 ``smsId``。
    """
    candidates: list[tuple[datetime, int, dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        sms_at = _parse_sms_time(str(row.get("time") or ""))
        if sms_at is None or sms_at < sent_at:
            continue
        try:
            sms_id = int(row.get("smsId") or 0)
        except (TypeError, ValueError):
            sms_id = 0
        candidates.append((sms_at, sms_id, row))
    if not candidates:
        return None
    # 最早时间优先；同秒取较小 smsId，稳定可测
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def fetch_fnyunhao_row_after(
    mobile: str,
    sent_at: datetime,
    *,
    client: Any | None = None,
) -> dict[str, Any] | None:
    """查蜂鸟列表，返回点击发送之后最早一条；无合格行则 ``None``。

    使用现有 ``FnyunhaoClient.fetch_sms_page``，不新增 common 公共 API。
    """
    phone = (mobile or "").strip()
    if not phone:
        raise SmsCodeError("手机号为空，无法查询蜂鸟云号短信")

    if client is None:
        from taskhub_phone import FnyunhaoClient

        client = FnyunhaoClient()

    body = client.fetch_sms_page(phone)
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return None
    return pick_earliest_sms_after(rows, sent_at)


def wait_login_sms_code(
    mobile: str,
    *,
    provider: str | None = None,
    sent_at: datetime | None = None,
    attempts: int | None = None,
    interval_sec: float | None = None,
    ensure_token_fn: Callable[..., str] | None = None,
    mysql_wait: Callable[..., str] | None = None,
    fnyunhao_wait: Callable[..., str] | None = None,
    fnyunhao_fetch_row: Callable[[], dict[str, Any] | None] | None = None,
) -> str:
    """按 provider 轮询登录短信验证码；超时返回空串（与两侧 wait 语义一致）。

    - ``mysql``：``taskhub_sms.wait_sms_code``；有 ``sent_at`` 时传
      ``since=sent_at-1min`` + ``not_before=sent_at``，避免吃到点击前旧码
      （对齐蜂鸟换票接码口径，防服务端拒旧验证码）
    - ``fnyunhao``：先 ``ensure_token``，再 ``taskhub_phone.wait_sms_code`` +
      「点击后最早一条」的 ``fetch_row``（需传入 ``sent_at``）
    """
    log = get_logger("doudian.browser.sms_code")
    phone = (mobile or "").strip()
    if not phone:
        raise SmsCodeError("手机号为空")

    kind = resolve_sms_provider(provider)
    log.info("步骤:登录接码 provider=%s phone=***%s", kind, phone[-4:] if len(phone) >= 4 else "")

    if kind == _PROVIDER_MYSQL:
        waiter = mysql_wait or wait_sms_code
        wait_kwargs: dict[str, Any] = {
            "attempts": attempts,
            "interval_sec": interval_sec,
        }
        # 点发送之后才算新码：宽查 1 分钟，再用 not_before 丢掉更早的旧短信
        if isinstance(sent_at, datetime):
            wait_kwargs["since"] = sent_at - timedelta(minutes=1)
            wait_kwargs["not_before"] = sent_at
            log.info(
                "步骤:mysql 接码时间窗 since=%s not_before=%s",
                wait_kwargs["since"].strftime("%Y-%m-%d %H:%M:%S"),
                sent_at.strftime("%Y-%m-%d %H:%M:%S"),
            )
        return waiter(phone, **wait_kwargs)

    # —— 蜂鸟路径 ——
    if sent_at is None:
        raise SmsCodeError("蜂鸟接码需要 sent_at（点击发送验证码时刻）")

    ensure = ensure_token_fn
    if ensure is None:
        from taskhub_phone import ensure_token as ensure

    try:
        ensure()
    except Exception as exc:  # noqa: BLE001 — 换票失败转业务错误
        raise SmsCodeError(f"蜂鸟云号换票失败: {exc}") from exc

    def _default_fetch() -> dict[str, Any] | None:
        return fetch_fnyunhao_row_after(phone, sent_at)

    fetch_row = fnyunhao_fetch_row or _default_fetch

    if fnyunhao_wait is None:
        from taskhub_phone import wait_sms_code as fnyunhao_wait
        from taskhub_phone import FnyunhaoError
    else:
        FnyunhaoError = Exception  # type: ignore[misc,assignment]

    try:
        return fnyunhao_wait(
            phone,
            attempts=attempts,
            interval_sec=interval_sec,
            fetch_row=fetch_row,
        )
    except FnyunhaoError as exc:
        raise SmsCodeError(f"蜂鸟云号查询失败: {exc}") from exc
