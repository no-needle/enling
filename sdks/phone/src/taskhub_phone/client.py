# -*- coding: utf-8 -*-
"""蜂鸟云号 HTTP 客户端：按手机号查短信列表，只取最新一条并抽验证码。

对齐抓包
--------
- ``GET /kuka-pro/web/sms/page``
- Query：``type=&mobile=&smsPlatformId=&pageNo=1&pageSize=10&pageNum=1``
- Header：``token``（JWT）、``Accept: application/json``、``Referer: …/sns``
- 成功：``code == 200``，``data.rows[0]`` 为最新一条（本包不翻页）

能力
----
- ``fetch_latest_sms(mobile)``：查一次，返回最新一行 dict（或 ``None``）
- ``wait_sms_code(mobile)``：轮询直到从 ``content`` 抽出 4～8 位码，或超时空串
- 抽码复用 ``taskhub_sms.extract_sms_code``，与 MySQL 接码行为一致

标准库 / 第三方
--------------
"""

from __future__ import annotations

# datetime：按短信 time 字段做 lookback 过滤。
from datetime import datetime, timedelta

# time：轮询 sleep。
import time

# typing：回调与返回类型。
from typing import Any, Callable

# urllib.parse：urlencode 拼查询串（与抓包字段顺序无关，键名对齐即可）。
from urllib.parse import urlencode

# requests：同步 GET；Session 可复用连接，单测可注入。
import requests

from taskhub_core.runlog import get_logger
from taskhub_sms import extract_sms_code

from .config import (
    load_fnyunhao_config,
    mask_token,
    require_token,
)

__all__ = [
    "FnyunhaoError",
    "FnyunhaoClient",
    "fetch_latest_sms",
    "wait_sms_code",
]

# 列表接口路径（相对 base_url）。
SMS_PAGE_PATH = "/kuka-pro/web/sms/page"


class FnyunhaoError(Exception):
    """蜂鸟云号请求或解析失败。"""


def _parse_sms_time(raw: str | None) -> datetime | None:
    """解析接口 ``time`` 字段（如 ``2026-11-25 17:59:20``）；失败返回 ``None``。"""
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _pick_latest_row(rows: list[Any]) -> dict[str, Any] | None:
    """从 ``data.rows`` 取最新一条。

    优先按 ``smsId`` 最大；否则按 ``time`` 最新；都不可比则取列表第一项
    （抓包分页常已按新→旧排）。
    """
    dict_rows = [r for r in rows if isinstance(r, dict)]
    if not dict_rows:
        return None

    def _sms_id(row: dict[str, Any]) -> int:
        try:
            return int(row.get("smsId") or 0)
        except (TypeError, ValueError):
            return 0

    if any(_sms_id(r) > 0 for r in dict_rows):
        return max(dict_rows, key=_sms_id)

    timed = [(r, _parse_sms_time(str(r.get("time") or ""))) for r in dict_rows]
    if any(t is not None for _, t in timed):
        # 无时间的排到最后，避免误当最新
        return max(
            timed,
            key=lambda item: item[1] or datetime.min,
        )[0]

    return dict_rows[0]


class FnyunhaoClient:
    """蜂鸟云号短信客户端。默认读 ``FNYUNHAO_TOKEN`` / ``FNYUNHAO_BASE_URL``。"""

    def __init__(
        self,
        *,
        token: str | None = None,
        base_url: str | None = None,
        timeout_sec: float | None = None,
        poll_attempts: int | None = None,
        poll_interval_sec: float | None = None,
        lookback_seconds: float | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self._cfg = load_fnyunhao_config(
            token=token,
            base_url=base_url,
            timeout_sec=timeout_sec,
            poll_attempts=poll_attempts,
            poll_interval_sec=poll_interval_sec,
            lookback_seconds=lookback_seconds,
        )
        # Session：连接复用；单测可注入 mock session。
        # trust_env=False：忽略 HTTP(S)_PROXY。本机经系统/Clash 代理访问
        # fnyunhao.com 常 SSL EOF；直连正常（见 docs/ChatGPT-Only-Clash.yaml）。
        if session is not None:
            self._session = session
        else:
            self._session = requests.Session()
            self._session.trust_env = False

    @property
    def token_configured(self) -> bool:
        return bool(str(self._cfg.get("token") or "").strip())

    @property
    def config_public(self) -> dict[str, Any]:
        """对外可打印的配置摘要（token 已脱敏）。"""
        return {
            "base_url": self._cfg["base_url"],
            "timeout_sec": self._cfg["timeout_sec"],
            "poll_attempts": self._cfg["poll_attempts"],
            "poll_interval_sec": self._cfg["poll_interval_sec"],
            "lookback_seconds": self._cfg["lookback_seconds"],
            "token": mask_token(str(self._cfg.get("token") or "")),
            "token_configured": self.token_configured,
        }

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Referer": f"{self._cfg['base_url']}/sns",
            "token": require_token(self._cfg),
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/158.0.0.0 Safari/537.36"
            ),
        }

    def fetch_sms_page(
        self,
        mobile: str,
        *,
        page_no: int = 1,
        page_size: int = 10,
        sms_platform_id: str = "",
        type_: str = "",
    ) -> dict[str, Any]:
        """原始列表接口；返回完整 JSON（``code`` / ``msg`` / ``data``）。"""
        phone = (mobile or "").strip()
        if not phone:
            raise FnyunhaoError("手机号为空，无法查询蜂鸟云号短信")

        query = urlencode(
            {
                "type": type_,
                "mobile": phone,
                "smsPlatformId": sms_platform_id,
                "pageNo": int(page_no),
                "pageSize": int(page_size),
                "pageNum": int(page_no),
            }
        )
        url = f"{self._cfg['base_url']}{SMS_PAGE_PATH}?{query}"
        try:
            resp = self._session.get(
                url,
                headers=self._headers(),
                timeout=float(self._cfg["timeout_sec"]),
            )
        except requests.RequestException as exc:
            raise FnyunhaoError(f"蜂鸟云号 HTTP 请求失败: {exc}") from exc

        if resp.status_code != 200:
            raise FnyunhaoError(
                f"蜂鸟云号 HTTP {resp.status_code}: {(resp.text or '')[:200]}"
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise FnyunhaoError(
                f"蜂鸟云号响应非 JSON: {(resp.text or '')[:200]}"
            ) from exc
        if not isinstance(body, dict):
            raise FnyunhaoError(f"蜂鸟云号响应类型异常: {type(body)!r}")

        code = body.get("code")
        try:
            code_int = int(code) if code is not None else -1
        except (TypeError, ValueError):
            code_int = -1
        if code_int != 200:
            msg = str(body.get("msg") or "")
            # 实测无效 JWT 返回 code=50004；空列表仍是 code=200，不能当过期。
            hint = ""
            if code_int in (401, 403, 50004) or "登录" in msg or "token" in msg.lower():
                hint = "（疑似 FNYUNHAO_TOKEN 无效或已过期，请重新登录蜂鸟云号后更新当前应用的 .env）"
            raise FnyunhaoError(
                f"蜂鸟云号查询失败 code={code} msg={msg or '-'}{hint}"
            )
        return body

    def fetch_latest_sms(
        self,
        mobile: str,
        *,
        lookback_seconds: float | None = None,
        sms_platform_id: str = "",
    ) -> dict[str, Any] | None:
        """查该手机号最新一条短信；无记录或超出 lookback 则 ``None``。

        返回行字段与接口一致（``smsId`` / ``mobile`` / ``content`` / ``time`` 等）。
        """
        body = self.fetch_sms_page(
            mobile, sms_platform_id=sms_platform_id
        )
        data = body.get("data") if isinstance(body.get("data"), dict) else {}
        rows = data.get("rows") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            return None

        latest = _pick_latest_row(rows)
        if latest is None:
            return None

        seconds = (
            float(lookback_seconds)
            if lookback_seconds is not None
            else float(self._cfg["lookback_seconds"])
        )
        if seconds > 0:
            sms_at = _parse_sms_time(str(latest.get("time") or ""))
            if sms_at is not None:
                cutoff = datetime.now() - timedelta(seconds=seconds)
                if sms_at < cutoff:
                    return None
        return latest

    def wait_sms_code(
        self,
        mobile: str,
        *,
        attempts: int | None = None,
        interval_sec: float | None = None,
        lookback_seconds: float | None = None,
        sms_platform_id: str = "",
        fetch_row: Callable[[], dict[str, Any] | None] | None = None,
    ) -> str:
        """轮询直到抽出验证码，或次数用尽返回空串。

        与 ``taskhub_sms.wait_sms_code`` 语义对齐：超时不抛错，返回 ``""``。
        """
        log = get_logger("taskhub_phone")
        phone = (mobile or "").strip()
        if not phone:
            raise FnyunhaoError("手机号为空")

        max_attempts = (
            int(attempts)
            if attempts is not None
            else int(self._cfg["poll_attempts"])
        )
        sleep_sec = (
            float(interval_sec)
            if interval_sec is not None
            else float(self._cfg["poll_interval_sec"])
        )
        fetcher = fetch_row or (
            lambda: self.fetch_latest_sms(
                phone,
                lookback_seconds=lookback_seconds,
                sms_platform_id=sms_platform_id,
            )
        )

        masked = f"***{phone[-4:]}" if len(phone) >= 4 else "***"
        log.info(
            "步骤:蜂鸟接码轮询 phone=%s attempts=%s interval=%ss token=%s",
            masked,
            max_attempts,
            sleep_sec,
            mask_token(str(self._cfg.get("token") or "")),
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
                log.info(
                    "步骤:蜂鸟接码成功 attempt=%s code_len=%s",
                    i + 1,
                    len(code),
                )
                return code
            if i + 1 < max_attempts:
                time.sleep(max(0.5, sleep_sec))

        log.warning(
            "步骤:蜂鸟接码超时 phone=%s last_content_len=%s",
            masked,
            len(last_content),
        )
        return ""


def fetch_latest_sms(
    mobile: str,
    *,
    lookback_seconds: float | None = None,
    sms_platform_id: str = "",
    client: FnyunhaoClient | None = None,
) -> dict[str, Any] | None:
    """模块级便捷入口：查最新一条短信。"""
    cli = client or FnyunhaoClient()
    return cli.fetch_latest_sms(
        mobile,
        lookback_seconds=lookback_seconds,
        sms_platform_id=sms_platform_id,
    )


def wait_sms_code(
    mobile: str,
    *,
    attempts: int | None = None,
    interval_sec: float | None = None,
    lookback_seconds: float | None = None,
    sms_platform_id: str = "",
    client: FnyunhaoClient | None = None,
    fetch_row: Callable[[], dict[str, Any] | None] | None = None,
) -> str:
    """模块级便捷入口：轮询抽码。"""
    cli = client or FnyunhaoClient()
    return cli.wait_sms_code(
        mobile,
        attempts=attempts,
        interval_sec=interval_sec,
        lookback_seconds=lookback_seconds,
        sms_platform_id=sms_platform_id,
        fetch_row=fetch_row,
    )
