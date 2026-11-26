# -*- coding: utf-8 -*-
"""蜂鸟云号登录换票：CDP 过人机 → getCode → MySQL 抽短信 → web/login。

对齐抓包
--------
1. 腾讯验证码（浏览器内完成；本包不逆向 ``cap_union_new_verify``）
2. ``GET /kuka-pro/common/getCode?type=1&mobile=&ticket=&randstr=``
3. ``POST /kuka-pro/web/login`` ``{"code","mobile","type":2}`` → ``data.token``

登录短信走 ``common.sms``（默认手机 ``19179655345``），**不**走蜂鸟短信列表
（换票时可能还没有有效 token）。

用法::

    from common.fnyunhao import ensure_token
    tok = ensure_token()  # 有效则复用；失效则打开登录页等人过验证码

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读 CDP / 超时等环境变量。
import os

# typing：配置与返回。
from typing import Any

# urllib.parse：拼 getCode 查询串。
from urllib.parse import urlencode

# requests：登录与发码 HTTP（验证码步骤除外）。
import requests

from common.defaults import resolve_cdp_url
from common.runlog import get_logger
from common.sms import SmsCodeError, wait_sms_code as wait_mysql_sms_code

from .client import FnyunhaoClient, FnyunhaoError
from .config import (
    FnyunhaoConfigError,
    load_fnyunhao_config,
    mask_token,
    resolve_login_mobile,
)
from .token_store import write_token_file

__all__ = [
    "probe_token",
    "request_login_sms",
    "login_with_sms_code",
    "capture_get_code_via_cdp",
    "refresh_token_via_cdp",
    "ensure_token",
]

GET_CODE_PATH = "/kuka-pro/common/getCode"
LOGIN_PATH = "/kuka-pro/web/login"
LOGIN_PAGE_PATH = "/system/login?debug=off"


def _login_headers(base_url: str) -> dict[str, str]:
    return {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": base_url,
        "Referer": f"{base_url}/system/login",
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/158.0.0.0 Safari/537.36"
        ),
    }


def probe_token(
    token: str | None = None,
    *,
    client: FnyunhaoClient | None = None,
    mobile: str | None = None,
) -> bool:
    """探活：用 token 调短信列表；``code==200`` 即有效（空列表也算有效）。"""
    log = get_logger("common.fnyunhao")
    if client is not None:
        cli = client
    elif token is not None:
        cli = FnyunhaoClient(token=token)
    else:
        cli = FnyunhaoClient()
    if not str(cli._cfg.get("token") or "").strip():
        return False
    phone = (mobile or resolve_login_mobile() or "10000000000").strip()
    try:
        cli.fetch_sms_page(phone)
    except FnyunhaoError as exc:
        log.info("步骤:蜂鸟 token 探活失败 err=%s", exc)
        return False
    except FnyunhaoConfigError:
        return False
    log.info(
        "步骤:蜂鸟 token 探活成功 token=%s",
        mask_token(str(cli._cfg.get("token") or "")),
    )
    return True


def request_login_sms(
    *,
    mobile: str,
    ticket: str,
    randstr: str,
    base_url: str | None = None,
    timeout_sec: float | None = None,
    session: requests.Session | None = None,
) -> dict[str, Any]:
    """调用 ``getCode`` 发登录短信（对齐抓包；无需旧 token）。"""
    cfg = load_fnyunhao_config(base_url=base_url, timeout_sec=timeout_sec)
    phone = (mobile or "").strip()
    tk = (ticket or "").strip()
    rs = (randstr or "").strip()
    if not phone:
        raise FnyunhaoError("getCode 手机号为空")
    if not tk or not rs:
        raise FnyunhaoError("getCode 缺少 ticket/randstr（须先过腾讯验证码）")

    query = urlencode(
        {"type": "1", "mobile": phone, "ticket": tk, "randstr": rs}
    )
    url = f"{cfg['base_url']}{GET_CODE_PATH}?{query}"
    sess = session or requests.Session()
    try:
        resp = sess.get(
            url,
            headers=_login_headers(cfg["base_url"]),
            timeout=float(cfg["timeout_sec"]),
        )
    except requests.RequestException as exc:
        raise FnyunhaoError(f"getCode HTTP 失败: {exc}") from exc
    if resp.status_code != 200:
        raise FnyunhaoError(
            f"getCode HTTP {resp.status_code}: {(resp.text or '')[:200]}"
        )
    try:
        body = resp.json()
    except ValueError as exc:
        raise FnyunhaoError(
            f"getCode 响应非 JSON: {(resp.text or '')[:200]}"
        ) from exc
    if not isinstance(body, dict) or int(body.get("code") or 0) != 200:
        raise FnyunhaoError(
            f"getCode 失败 code={body.get('code') if isinstance(body, dict) else '-'} "
            f"msg={(body.get('msg') if isinstance(body, dict) else body)!r}"
        )
    return body


def login_with_sms_code(
    *,
    mobile: str,
    code: str,
    base_url: str | None = None,
    timeout_sec: float | None = None,
    session: requests.Session | None = None,
    persist: bool = True,
) -> str:
    """``POST /web/login``，返回 JWT；默认写入 ``.fnyunhao_token``。"""
    cfg = load_fnyunhao_config(base_url=base_url, timeout_sec=timeout_sec)
    phone = (mobile or "").strip()
    sms = (code or "").strip()
    if not phone:
        raise FnyunhaoError("登录手机号为空")
    if not sms:
        raise FnyunhaoError("登录短信验证码为空")

    url = f"{cfg['base_url']}{LOGIN_PATH}"
    sess = session or requests.Session()
    try:
        resp = sess.post(
            url,
            json={"code": sms, "mobile": phone, "type": 2},
            headers=_login_headers(cfg["base_url"]),
            timeout=float(cfg["timeout_sec"]),
        )
    except requests.RequestException as exc:
        raise FnyunhaoError(f"login HTTP 失败: {exc}") from exc
    if resp.status_code != 200:
        raise FnyunhaoError(
            f"login HTTP {resp.status_code}: {(resp.text or '')[:200]}"
        )
    try:
        body = resp.json()
    except ValueError as exc:
        raise FnyunhaoError(
            f"login 响应非 JSON: {(resp.text or '')[:200]}"
        ) from exc
    if not isinstance(body, dict) or int(body.get("code") or 0) != 200:
        raise FnyunhaoError(
            f"login 失败 code={body.get('code') if isinstance(body, dict) else '-'} "
            f"msg={(body.get('msg') if isinstance(body, dict) else body)!r}"
        )
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    token = str((data or {}).get("token") or "").strip()
    if not token:
        raise FnyunhaoError("login 成功但响应无 data.token")
    if persist:
        path = write_token_file(token)
        get_logger("common.fnyunhao").info(
            "步骤:蜂鸟 token 已落盘 path=%s token=%s",
            path,
            mask_token(token),
        )
    return token


def capture_get_code_via_cdp(
    *,
    mobile: str | None = None,
    cdp_url: str | None = None,
    timeout_s: float | None = None,
) -> dict[str, str]:
    """CDP 打开登录页，等人过腾讯验证码；截获 ``getCode`` 成功请求。

    返回 ``{"mobile","ticket","randstr"}``。页面若已自动发码，调用方勿再调
    ``request_login_sms``（ticket 一次性）。
    """
    from common.browser.listen import parse_query

    log = get_logger("common.fnyunhao")
    phone = resolve_login_mobile(mobile)
    url = resolve_cdp_url(cdp_url, os.getenv("FNYUNHAO_CHROME_CDP"))
    wait_s = float(
        timeout_s
        if timeout_s is not None
        else (os.getenv("FNYUNHAO_CAPTCHA_TIMEOUT_SEC") or "180")
    )
    cfg = load_fnyunhao_config()
    login_url = f"{cfg['base_url']}{LOGIN_PAGE_PATH}"

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise FnyunhaoError(
            "缺少 playwright。请执行: pip install playwright"
        ) from exc

    log.info(
        "步骤:蜂鸟 CDP 登录页 mobile=%s cdp=%s timeout=%ss",
        f"***{phone[-4:]}" if len(phone) >= 4 else "***",
        url,
        wait_s,
    )

    pw = sync_playwright().start()
    browser = None
    try:
        try:
            browser = pw.chromium.connect_over_cdp(url)
        except Exception as exc:
            raise FnyunhaoError(
                f"无法连接 CDP {url!r}：{exc}。请先启动带调试端口的 Chrome。"
            ) from exc

        contexts = list(browser.contexts or [])
        if not contexts:
            raise FnyunhaoError("CDP 浏览器无 context，请先打开任意标签页。")
        page = contexts[0].new_page()
        page.goto(login_url, wait_until="domcontentloaded", timeout=60_000)

        # 尽量预填手机号；失败则靠人工填写
        filled = False
        for sel in (
            'input[type="tel"]',
            'input[placeholder*="手机"]',
            'input[placeholder*="手机号"]',
            'input[maxlength="11"]',
        ):
            loc = page.locator(sel)
            try:
                if loc.count() > 0:
                    loc.first.fill(phone, timeout=3000)
                    filled = True
                    break
            except Exception:
                continue
        log.info(
            "步骤:蜂鸟登录页已打开 filled_mobile=%s —— 请在浏览器完成腾讯验证码并触发获取验证码",
            filled,
        )

        # 尝试点「获取验证码」触发弹窗；没有按钮也不阻塞
        try:
            btn = page.get_by_text("获取验证码")
            if btn.count() > 0:
                btn.first.click(timeout=3000)
        except Exception:
            pass

        def _is_get_code(resp: Any) -> bool:
            u = getattr(resp, "url", "") or ""
            return GET_CODE_PATH in u

        try:
            resp = page.wait_for_event(
                "response",
                predicate=_is_get_code,
                timeout=max(1.0, wait_s) * 1000,
            )
        except Exception as exc:
            raise FnyunhaoError(
                f"等待 getCode 超时（{wait_s}s）。请确认已过腾讯验证码并成功发码。"
            ) from exc

        status = int(getattr(resp, "status", 0) or 0)
        try:
            body = resp.json()
        except Exception:
            body = {}
        if status != 200 or not isinstance(body, dict) or int(body.get("code") or 0) != 200:
            raise FnyunhaoError(
                f"getCode 未成功 status={status} "
                f"code={body.get('code') if isinstance(body, dict) else '-'} "
                f"msg={(body.get('msg') if isinstance(body, dict) else '')!r}"
            )

        qs = parse_query(resp.url)
        ticket = (qs.get("ticket") or "").strip()
        randstr = (qs.get("randstr") or "").strip()
        mob = (qs.get("mobile") or phone).strip()
        if not ticket or not randstr:
            # 页面已发码成功即可；ticket 已消费，后续只抽短信 + login
            log.warning("步骤:getCode 成功但 URL 未解析到 ticket/randstr，将仅依赖已发短信")
        log.info(
            "步骤:已截获 getCode mobile=%s ticket_len=%s",
            f"***{mob[-4:]}" if len(mob) >= 4 else "***",
            len(ticket),
        )
        return {"mobile": mob, "ticket": ticket, "randstr": randstr, "sms_sent": "1"}
    finally:
        try:
            if browser is not None:
                browser.close()
        finally:
            pw.stop()


def refresh_token_via_cdp(
    *,
    mobile: str | None = None,
    cdp_url: str | None = None,
    captcha_timeout_s: float | None = None,
    persist: bool = True,
) -> str:
    """完整换票：CDP 发码 → MySQL 抽码 → login → 落盘。"""
    log = get_logger("common.fnyunhao")
    phone = resolve_login_mobile(mobile)
    captured = capture_get_code_via_cdp(
        mobile=phone,
        cdp_url=cdp_url,
        timeout_s=captcha_timeout_s,
    )
    # 页面已调 getCode 成功则不必重复；若只有 ticket 无 sms_sent 再补发
    if captured.get("sms_sent") != "1" and captured.get("ticket"):
        request_login_sms(
            mobile=captured["mobile"] or phone,
            ticket=captured["ticket"],
            randstr=captured["randstr"],
        )

    try:
        sms_code = wait_mysql_sms_code(phone)
    except SmsCodeError as exc:
        raise FnyunhaoError(f"登录短信接码失败: {exc}") from exc
    if not sms_code:
        raise FnyunhaoError(
            f"登录短信超时未抽到码 phone=***{phone[-4:] if len(phone) >= 4 else ''}。"
            "请确认 MySQL 接码表已写入该号短信。"
        )
    log.info("步骤:登录短信已抽出 code_len=%s", len(sms_code))
    return login_with_sms_code(
        mobile=phone, code=sms_code, persist=persist
    )


def ensure_token(
    *,
    token: str | None = None,
    force_refresh: bool = False,
    mobile: str | None = None,
    cdp_url: str | None = None,
    captcha_timeout_s: float | None = None,
    persist: bool = True,
    client: FnyunhaoClient | None = None,
) -> str:
    """保证有可用 JWT：探活通过则复用，否则 CDP 换票。

    返回当前有效 token（已写入本地文件，除非 ``persist=False``）。
    """
    log = get_logger("common.fnyunhao")
    cli = client or FnyunhaoClient(token=token)
    current = (token if token is not None else str(cli._cfg.get("token") or "")).strip()

    if not force_refresh and current and probe_token(current, client=cli):
        return current

    log.info("步骤:蜂鸟 token 需换票 force=%s had_token=%s", force_refresh, bool(current))
    new_tok = refresh_token_via_cdp(
        mobile=mobile,
        cdp_url=cdp_url,
        captcha_timeout_s=captcha_timeout_s,
        persist=persist,
    )
    # 刷新调用方 / 默认客户端配置
    cli._cfg["token"] = new_tok
    if client is None:
        # 同步到环境，便于同进程后续 load_fnyunhao_config
        os.environ["FNYUNHAO_TOKEN"] = new_tok
    return new_tok
