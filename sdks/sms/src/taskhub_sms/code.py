# -*- coding: utf-8 -*-
"""从 MySQL 接码表轮询短信验证码（对照影刀 process37「获取验证码」）。

算法
----
1. 连 ``MYSQL_DATABASE``（影刀多为 ``operation``）
2. 最多 N 轮查 ``sms_verification_code``：
   ``phone = ? AND created_at > since``
   （``since`` 优先；否则 ``now - lookback_minutes``）
3. 取 ``id`` 最大的一条；从 ``content`` 抽出 4～8 位数字验证码
4. 轮间 sleep；始终无码则返回空串

配置（当前应用的 ``.env``）
-----------------
- ``MYSQL_HOST`` / ``MYSQL_USER`` / ``MYSQL_PASSWORD`` / ``MYSQL_DATABASE``
- ``SMS_TABLE``（默认 ``sms_verification_code``）
- ``SMS_POLL_ATTEMPTS``（默认 10）
- ``SMS_POLL_INTERVAL_SEC``（默认 6）
- ``SMS_LOOKBACK_MINUTES``（默认 2）

兼容：若未设 ``SMS_*``，回退读 ``DOUDIAN_SMS_*``（历史抖店变量）。

标准库 / 第三方
--------------
"""

from __future__ import annotations

# datetime：计算回看窗口起点。
from datetime import datetime, timedelta

# os：读 MYSQL_* / SMS_* 配置。
import os

# re：从短信正文抽验证码数字。
import re

# time：轮询 sleep。
import time

# typing：可选 MysqlClient / fetch 注入（单测 mock）。
from typing import Any, Callable

from taskhub_core.runlog import get_logger

__all__ = [
    "DEFAULT_SMS_TABLE",
    "SmsCodeError",
    "extract_sms_code",
    "fetch_latest_sms_row",
    "probe_sms_db",
    "wait_sms_code",
]

# 默认表名：与影刀 process37 一致。
DEFAULT_SMS_TABLE = "sms_verification_code"


class SmsCodeError(Exception):
    """接码失败（配置缺失、库不可达、超时无码等）。"""


def extract_sms_code(content: str) -> str:
    """从短信正文提取验证码。

    优先匹配独立的 4～8 位数字（常见短信码）；否则回退「正文里第一个数字」。
    """
    text = str(content or "")
    if not text.strip():
        return ""
    m = re.search(r"(?<!\d)(\d{4,8})(?!\d)", text)
    if m:
        return m.group(1)
    m = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    return m.group(0) if m else ""


def _env_first(*names: str) -> str:
    for name in names:
        raw = (os.getenv(name) or "").strip()
        if raw:
            return raw
    return ""


def _env_int(*names: str, default: int) -> int:
    raw = _env_first(*names)
    if not raw:
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _env_float(*names: str, default: float) -> float:
    raw = _env_first(*names)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _resolve_table(table: str | None = None) -> str:
    if table and str(table).strip():
        return str(table).strip()
    return (
        _env_first("SMS_TABLE", "DOUDIAN_SMS_TABLE") or DEFAULT_SMS_TABLE
    ).strip()


def _require_mysql_ready() -> None:
    """接码前检查当前应用的 ``.env`` 的 MYSQL_*；密码空时直接说清。"""
    host = (os.getenv("MYSQL_HOST") or "").strip()
    user = (os.getenv("MYSQL_USER") or "").strip()
    database = (os.getenv("MYSQL_DATABASE") or "").strip()
    password = os.getenv("MYSQL_PASSWORD")
    missing = [
        name
        for name, val in (
            ("MYSQL_HOST", host),
            ("MYSQL_USER", user),
            ("MYSQL_DATABASE", database),
        )
        if not val
    ]
    if missing:
        raise SmsCodeError(
            "缺少 MySQL 配置: "
            + ", ".join(missing)
            + "。请写在当前应用的 .env（接码库多为 operation）。"
        )
    if password is None or str(password) == "":
        raise SmsCodeError(
            "MYSQL_PASSWORD 为空。请在当前应用的 .env 填写接码库密码后再查短信表。"
        )


def probe_sms_db(*, table: str | None = None) -> dict[str, Any]:
    """连通性探测：连库 → DESCRIBE 接码表 → 返回字段摘要（不含短信正文）。"""
    _require_mysql_ready()
    from taskhub_db import DbError, MysqlClient

    table_name = _resolve_table(table)
    try:
        db = MysqlClient()
        meta = db.describe(table_name)
    except DbError as exc:
        raise SmsCodeError(str(exc)) from exc
    return {
        "ok": True,
        "host": (os.getenv("MYSQL_HOST") or "").strip(),
        "database": (os.getenv("MYSQL_DATABASE") or "").strip(),
        "table": table_name,
        "fields": list(meta.get("fields") or []),
        "has_primary_key": bool(meta.get("has_primary_key")),
    }


def _parse_row_created_at(row: dict[str, Any]) -> datetime | None:
    """解析接码行 ``created_at``；失败返回 None。"""
    raw = row.get("created_at")
    if isinstance(raw, datetime):
        return raw
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text[:26], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def fetch_latest_sms_row(
    phone: str,
    *,
    lookback_minutes: float | None = None,
    since: datetime | None = None,
    not_before: datetime | None = None,
    table: str | None = None,
    client: Any | None = None,
) -> dict[str, Any] | None:
    """查该手机号在时间窗内最新一条短信；无则 ``None``。

    时间窗
    ------
    - 传 ``since``：SQL ``created_at > since``（宽查，如通过时刻 − 1 分钟）
    - 否则：``created_at > now - lookback_minutes``（默认 2 分钟）
    - 传 ``not_before``：在结果集中再过滤 ``created_at >= not_before``
      （如通过时刻，避免吃到「通过前 1 分钟内」的旧短信）
    """
    log = get_logger("taskhub_sms")
    mobile = (phone or "").strip()
    if not mobile:
        raise SmsCodeError("手机号为空，无法查接码表")

    if since is not None:
        since_dt = since if isinstance(since, datetime) else datetime.now()
    else:
        minutes = (
            float(lookback_minutes)
            if lookback_minutes is not None
            else _env_float(
                "SMS_LOOKBACK_MINUTES",
                "DOUDIAN_SMS_LOOKBACK_MINUTES",
                default=2.0,
            )
        )
        since_dt = datetime.now() - timedelta(minutes=max(0.1, minutes))
    since_text = since_dt.strftime("%Y-%m-%d %H:%M:%S")
    table_name = _resolve_table(table)
    masked = f"***{mobile[-4:]}" if len(mobile) >= 4 else "***"
    not_before_text = (
        not_before.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(not_before, datetime)
        else "-"
    )

    if client is None:
        _require_mysql_ready()
        from taskhub_db import DbError, MysqlClient

        try:
            db = MysqlClient()
        except DbError as exc:
            raise SmsCodeError(str(exc)) from exc
    else:
        db = client

    try:
        rows = db.query(
            table=table_name,
            where="phone = %s AND created_at > %s",
            params=(mobile, since_text),
        )
    except Exception as exc:  # noqa: BLE001 — DbError / 注入 mock
        raise SmsCodeError(f"查询接码表失败: {exc}") from exc

    raw_n = len(rows) if isinstance(rows, list) else 0
    if not rows:
        log.info(
            "步骤:接码查询 phone=%s since=%s not_before=%s table=%s rows=0",
            masked,
            since_text,
            not_before_text,
            table_name,
        )
        return None

    filtered: list[dict[str, Any]] = [r for r in rows if isinstance(r, dict)]
    if isinstance(not_before, datetime):
        # 只留 created_at >= not_before，避免吃到「宽查窗」里通过前的旧短信
        keep: list[dict[str, Any]] = []
        for r in filtered:
            created = _parse_row_created_at(r)
            if created is not None and created >= not_before:
                keep.append(r)
        filtered = keep

    log.info(
        "步骤:接码查询 phone=%s since=%s not_before=%s table=%s rows=%s after_filter=%s",
        masked,
        since_text,
        not_before_text,
        table_name,
        raw_n,
        len(filtered),
    )
    if not filtered:
        return None
    try:
        row = max(filtered, key=lambda r: int(r.get("id") or 0))
    except (TypeError, ValueError):
        row = filtered[-1]
    # 不打印正文（可能含验证码）；只打 id / created_at / 长度
    log.info(
        "步骤:接码命中 id=%s created_at=%s content_len=%s",
        row.get("id"),
        row.get("created_at"),
        len(str(row.get("content") or "")),
    )
    return row


def wait_sms_code(
    phone: str,
    *,
    attempts: int | None = None,
    interval_sec: float | None = None,
    lookback_minutes: float | None = None,
    since: datetime | None = None,
    not_before: datetime | None = None,
    table: str | None = None,
    client: Any | None = None,
    fetch_row: Callable[..., dict[str, Any] | None] | None = None,
) -> str:
    """轮询接码表直到抽出验证码，或次数用尽返回空串。

    公共入口：各业务登录在点「获取验证码」/人机通过后调用。
    默认 10 次 × 间隔 6 秒；时间窗见 ``fetch_latest_sms_row``
    （``since``=通过时刻−1分钟；``not_before``=通过时刻，丢掉更早的旧短信）。
    """
    log = get_logger("taskhub_sms")
    mobile = (phone or "").strip()
    if not mobile:
        raise SmsCodeError("手机号为空")

    max_attempts = (
        int(attempts)
        if attempts is not None
        else _env_int(
            "SMS_POLL_ATTEMPTS",
            "DOUDIAN_SMS_POLL_ATTEMPTS",
            default=10,
        )
    )
    sleep_sec = (
        float(interval_sec)
        if interval_sec is not None
        else _env_float(
            "SMS_POLL_INTERVAL_SEC",
            "DOUDIAN_SMS_POLL_INTERVAL_SEC",
            default=6.0,
        )
    )
    fetcher = fetch_row or (
        lambda: fetch_latest_sms_row(
            mobile,
            lookback_minutes=lookback_minutes,
            since=since,
            not_before=not_before,
            table=table,
            client=client,
        )
    )

    masked = f"***{mobile[-4:]}" if len(mobile) >= 4 else "***"
    since_text = (
        since.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(since, datetime)
        else f"lookback={lookback_minutes if lookback_minutes is not None else 'default'}m"
    )
    not_before_text = (
        not_before.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(not_before, datetime)
        else "-"
    )
    log.info(
        "步骤:接码轮询 phone=%s since=%s not_before=%s attempts=%s interval=%ss",
        masked,
        since_text,
        not_before_text,
        max_attempts,
        sleep_sec,
    )

    last_content = ""
    for i in range(max(1, max_attempts)):
        row = fetcher()
        content = ""
        if isinstance(row, dict):
            content = str(row.get("content") or "")
            last_content = content
        code = extract_sms_code(content)
        if code:
            log.info("步骤:接码成功 attempt=%s code_len=%s", i + 1, len(code))
            return code
        log.info("步骤:接码未命中 attempt=%s/%s", i + 1, max_attempts)
        if i + 1 < max_attempts:
            time.sleep(max(0.5, sleep_sec))

    log.warning(
        "步骤:接码超时 phone=%s since=%s last_content_len=%s",
        masked,
        since_text,
        len(last_content),
    )
    return ""
