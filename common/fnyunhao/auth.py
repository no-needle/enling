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
# 对齐影刀 process72：打开首页；若出现「短信登录」再切到短信登录表单。
# 注意：蜂鸟登录页不要加 ?debug=off（那是 waai 站点约定）；加了会被重定向打断 goto。
HOME_PAGE_PATH = "/home"
LOGIN_PAGE_PATH = "/system/login"

# 影刀选择器来源：
# xbot_robot/selectorsV2.xml → group「fnyunhao.com/system/login」
# 顺序必须：点「短信登录」→ 填手机号 → 点「获取验证码」→（滑块）→ 填短信码 → 登录
SEL_SMS_LOGIN_TAB = 'div.formBox .tabs div.tab:has-text("短信登录")'
# 影刀 XML 曾写 placeholder=请输入手机号；线上现为「请输入手机号码」
SEL_MOBILE_INPUT = (
    'form.el-form.right-form input.el-input__inner[type="tel"]'
)
SEL_MOBILE_INPUT_FALLBACKS = (
    'input.el-input__inner[type="tel"][placeholder*="手机号"]',
    'input.el-input__inner[placeholder="请输入手机号码"]',
    'input.el-input__inner[placeholder="请输入手机号"]',
)
SEL_GET_CODE_BTN = "form.el-form.right-form button.code-btn"
# 「输入框_el-input」= 短信验证码框；「登录_2」= 主登录按钮
SEL_SMS_CODE_INPUT = (
    'form.el-form.right-form input.el-input__inner'
    '[placeholder="请输入验证码"]'
)
SEL_LOGIN_BTN = "form.el-form.right-form button.submit-btn.el-button--primary"
# 腾讯滑块 iframe / 背景（影刀 块元素_slideBg / slideBg_1）
SEL_TCAPTCHA_IFRAME = "#tcaptcha_iframe_dy"
SEL_SLIDE_BG = "#slideBg"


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
    # 对齐影刀 process72：先开 /home；必要时再落到登录页。
    home_url = f"{cfg['base_url']}{HOME_PAGE_PATH}"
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

        def _safe_goto(target: str) -> None:
            """goto；若被站点二次导航打断，只要最终落到同站页面就继续。"""
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=60_000)
            except Exception as exc:
                cur = page.url or ""
                if "fnyunhao.com" in cur:
                    log.warning(
                        "步骤:导航被重定向打断 target=%s current=%s err=%s",
                        target,
                        cur,
                        exc,
                    )
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=30_000)
                    except Exception:
                        pass
                else:
                    raise
            # 等登录壳渲染出 tabs（Nuxt/Vue 水合后再点）
            try:
                page.wait_for_selector(SEL_SMS_LOGIN_TAB, timeout=20_000)
            except Exception:
                page.wait_for_timeout(1500)

        def _click_sms_login_tab() -> bool:
            """点「短信登录」Tab（影刀 selectorsV2「短信登录」= formBox.tabs.tab）。

            只点 tabs 内元素，避免首页其它「短信登录」文案误点。
            """
            try:
                tab = page.locator(SEL_SMS_LOGIN_TAB)
                if tab.count() == 0:
                    return False
                tab.first.click(timeout=8000)
                # 点完 Tab 后等手机号框出现（线上 placeholder=请输入手机号码）
                try:
                    page.wait_for_selector(
                        'input[type="tel"]', state="visible", timeout=10_000
                    )
                except Exception:
                    page.wait_for_timeout(1500)
                return True
            except Exception as exc:
                log.warning("步骤:点击短信登录失败 err=%s", exc)
            return False

        def _fill_mobile() -> bool:
            """填手机号（影刀「输入框_el-input__inner」；线上 placeholder=请输入手机号码）。

            前缀图标 ``el-input__prefix`` / caret 常拦截 click，故用 force 点击或直接 fill。
            """
            last_err: Exception | None = None
            for sel in (SEL_MOBILE_INPUT, *SEL_MOBILE_INPUT_FALLBACKS, 'input[type="tel"]'):
                try:
                    loc = page.locator(sel)
                    if loc.count() == 0:
                        continue
                    inp = loc.first
                    if not inp.is_visible():
                        continue
                    try:
                        inp.click(timeout=2000, force=True)
                    except Exception:
                        pass
                    inp.fill(phone, timeout=5000, force=True)
                    log.info("步骤:已填手机号 selector=%s", sel)
                    return True
                except Exception as exc:  # noqa: BLE001 — 逐个回退选择器
                    last_err = exc
                    continue
            log.warning("步骤:填写手机号失败 err=%s", last_err)
            return False

        def _click_get_code() -> bool:
            """点「获取验证码」按钮（影刀 selector = button.code-btn）。"""
            try:
                btn = page.locator(SEL_GET_CODE_BTN)
                if btn.count() == 0:
                    btn = page.locator('button:has-text("获取验证码")')
                if btn.count() > 0:
                    btn.first.click(timeout=8000)
                    return True
            except Exception as exc:
                log.warning("步骤:点击获取验证码失败 err=%s", exc)
            return False

        # 选择器采集页是 /system/login，优先直达（避免 /home 误点）。
        _safe_goto(login_url)
        page.wait_for_timeout(1000)
        sms_tab_clicked = _click_sms_login_tab()
        if not sms_tab_clicked:
            _safe_goto(home_url)
            page.wait_for_timeout(1000)
            sms_tab_clicked = _click_sms_login_tab()
            if sms_tab_clicked and page.locator(SEL_MOBILE_INPUT).count() == 0:
                _safe_goto(login_url)
                page.wait_for_timeout(1000)
                sms_tab_clicked = _click_sms_login_tab()

        if not sms_tab_clicked:
            raise FnyunhaoError(
                "未找到「短信登录」Tab。"
                "请打开 https://fnyunhao.com/system/login"
                "（对齐影刀 selectorsV2：div.formBox .tabs div.tab）。"
            )

        filled = _fill_mobile()
        if not filled:
            raise FnyunhaoError(
                "已点「短信登录」但仍未找到手机号输入框"
                "（线上 placeholder 多为「请输入手机号码」）。"
            )

        def _is_get_code(resp: Any) -> bool:
            u = getattr(resp, "url", "") or ""
            return GET_CODE_PATH in u

        # 必须先挂 expect_response，再点获取验证码/拖滑块，否则会漏掉已发出的 getCode
        try:
            with page.expect_response(
                _is_get_code, timeout=max(1.0, wait_s) * 1000
            ) as resp_info:
                get_code_clicked = _click_get_code()
                log.info(
                    "步骤:蜂鸟登录 UI sms_tab=%s filled_mobile=%s get_code=%s",
                    sms_tab_clicked,
                    filled,
                    get_code_clicked,
                )
                if not get_code_clicked:
                    log.warning("步骤:未自动点到获取验证码，请在浏览器手动点击")

                # 本地图像处理过腾讯滑块；失败则等人手拖，仍由 expect 收 getCode
                try:
                    from common.captcha import (
                        SliderCaptchaError,
                        solve_tencent_double_slider,
                    )

                    slid = solve_tencent_double_slider(
                        page,
                        iframe_selector=SEL_TCAPTCHA_IFRAME,
                        background_selector=SEL_SLIDE_BG,
                        retry=5,
                        wait_iframe_sec=10.0,
                    )
                    log.info("步骤:本地滑块已拖动 result=%s", slid)
                except SliderCaptchaError as exc:
                    log.warning(
                        "步骤:本地滑块未自动通过，请人工拖动 err=%s", exc
                    )
                except Exception as exc:  # noqa: BLE001
                    log.warning("步骤:本地滑块异常，请人工拖动 err=%s", exc)

            resp = resp_info.value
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
