# -*- coding: utf-8 -*-
"""蜂鸟云号登录换票：自动化 CDP 过人机 → getCode → MySQL 抽短信 → **页面填码点登录**。

对齐抓包 / 影刀
--------------
1. 腾讯验证码（浏览器内完成；本包不逆向 ``cap_union_new_verify``）
2. ``GET /kuka-pro/common/getCode?...``（点获取验证码 + 滑块后由页面发出）
3. 查库抽码后填「请输入验证码」→ 点「登录」→ 截获 ``POST /kuka-pro/web/login`` 的 ``data.token``

浏览器：``ensure_automation_chrome_cdp`` → ``connect_over_cdp``，与抖店共用
``.chrome_automation_profile`` 同一 Chrome 进程（新开标签，不另起 profile）。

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

# datetime：getCode 通过时刻；接码 since = 通过时刻 − 1 分钟。
from datetime import datetime, timedelta

# time：等 getCode 落袋短轮询。
import time

# typing：配置与返回。
from typing import Any

# urllib.parse：拼 getCode 查询串，并识别登录响应路径。
from urllib.parse import urlencode, urlsplit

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
SEL_SMS_CODE_INPUT_FALLBACKS = (
    'input.el-input__inner[placeholder="请输入验证码"]',
    'input[placeholder*="验证码"]',
)
# 线上 class 为 submit-btn el-button--primary；不一定带 form 前缀也能点到
SEL_LOGIN_BTN = "form.el-form.right-form button.submit-btn.el-button--primary"
SEL_LOGIN_BTN_FALLBACKS = (
    "button.submit-btn.el-button--primary",
    'button.submit-btn:has-text("登录")',
    'button.el-button--primary:has-text("登录")',
)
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
    after_get_code: Any | None = None,
) -> dict[str, str]:
    """CDP 打开登录页，过人机并截获 ``getCode``。

    返回 ``{"mobile","ticket","randstr","verified_at",...}``。
    若传入 ``after_get_code(page, captured)``，在**同一标签页未关闭前**回调
   （供填短信码 + 点登录）；回调返回值若为 dict 则作为本函数返回值。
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

    # 运行期硬性规定：自动化 profile + 统一 CDP（与抖店同窗）
    from common.browser import ChromeLaunchError, ensure_automation_chrome_cdp

    try:
        ensured = ensure_automation_chrome_cdp(url)
        url = str(ensured.get("cdp_url") or url).rstrip("/")
    except ChromeLaunchError as exc:
        raise FnyunhaoError(
            f"无法准备自动化 Chrome CDP：{exc}。"
            "请确认 .chrome_automation_profile 可用，或抖店自动化窗已开并暴露调试口。"
        ) from exc

    log.info(
        "步骤:蜂鸟 CDP 登录页 mobile=%s cdp=%s timeout=%ss profile=automation",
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
                f"无法连接自动化 CDP {url!r}：{exc}。"
                "请确认抖店自动化窗已带调试口，或 ensure_automation_chrome_cdp 已拉起。"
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

        # 用 response 监听而非 expect_response 包住整段滑块：
        # 否则 getCode 已成功时仍会卡在云码/本地重试里继续拖、刷。
        from common.captcha.tcaptcha_slider import _iframe_gone as _tcaptcha_iframe_gone

        get_code_holder: dict[str, Any] = {}
        # 滑块 iframe 必须「出现过再消失」才算过码；尚未弹出不能当通过
        slider_seen = {"v": False}

        def _on_response(resp: Any) -> None:
            try:
                u = getattr(resp, "url", "") or ""
                if GET_CODE_PATH not in u:
                    return
                if "resp" in get_code_holder:
                    return
                get_code_holder["resp"] = resp
                log.info("步骤:监听到 getCode，后续停止滑块操作")
            except Exception:
                pass

        def _get_code_done() -> bool:
            return "resp" in get_code_holder

        def _note_slider_visibility() -> bool:
            """更新是否见过滑块；返回当前是否仍可见。"""
            try:
                gone = bool(_tcaptcha_iframe_gone(page, SEL_TCAPTCHA_IFRAME))
            except Exception:
                return False
            if not gone:
                slider_seen["v"] = True
                return True
            return False

        def _should_abort_slider() -> bool:
            """停手条件：已收到 getCode，或滑块曾出现后又关闭。"""
            if _get_code_done():
                return True
            visible = _note_slider_visibility()
            if visible:
                return False
            # 不见了：只有曾经出现过才视为过码（避免点完按钮、iframe 未挂上就误判）
            return bool(slider_seen["v"])

        page.on("response", _on_response)
        try:
            get_code_clicked = _click_get_code()
            log.info(
                "步骤:蜂鸟登录 UI sms_tab=%s filled_mobile=%s get_code=%s",
                sms_tab_clicked,
                filled,
                get_code_clicked,
            )
            if not get_code_clicked:
                log.warning("步骤:未自动点到获取验证码，请在浏览器手动点击")

            # 云码双缺口（对齐抖店 22222→20225）→ 本地
            # 入口只按 getCode 决定是否跳过；iframe「未出现」绝不跳过
            try:
                from common.captcha import (
                    SliderCaptchaError,
                    solve_tencent_double_slider,
                    solve_tencent_slider_with_jfbym,
                )

                if not _get_code_done():
                    try:
                        slid = solve_tencent_slider_with_jfbym(
                            page,
                            iframe_selector=SEL_TCAPTCHA_IFRAME,
                            retry=5,
                            wait_iframe_sec=15.0,
                            should_abort=_should_abort_slider,
                        )
                        log.info("步骤:云码双缺口滑块已过 result=%s", slid)
                    except SliderCaptchaError as jfbym_exc:
                        if _should_abort_slider():
                            log.info(
                                "步骤:云码未完整过但 getCode/滑块已结束，跳过本地滑块"
                            )
                        else:
                            log.warning(
                                "步骤:云码双缺口未过，回退本地算法 err=%s",
                                jfbym_exc,
                            )
                            slid = solve_tencent_double_slider(
                                page,
                                iframe_selector=SEL_TCAPTCHA_IFRAME,
                                background_selector=SEL_SLIDE_BG,
                                retry=3,
                                wait_iframe_sec=8.0,
                                should_abort=_should_abort_slider,
                            )
                            log.info("步骤:本地滑块已拖动 result=%s", slid)
                else:
                    log.info("步骤:getCode 已到，跳过自动过码")
            except SliderCaptchaError as exc:
                if not _should_abort_slider():
                    log.warning(
                        "步骤:滑块未自动通过，请人工拖动 err=%s", exc
                    )
            except Exception as exc:  # noqa: BLE001
                if not _should_abort_slider():
                    log.warning("步骤:滑块异常，请人工拖动 err=%s", exc)

            deadline = time.time() + max(1.0, wait_s)
            while not _get_code_done() and time.time() < deadline:
                time.sleep(0.25)
            if not _get_code_done():
                raise FnyunhaoError(
                    f"等待 getCode 超时（{wait_s}s）。请确认已过腾讯验证码并成功发码。"
                )
            resp = get_code_holder["resp"]
        finally:
            try:
                page.remove_listener("response", _on_response)
            except Exception:
                pass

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
        verified_at = datetime.now()
        log.info(
            "步骤:已截获 getCode mobile=%s ticket_len=%s verified_at=%s",
            f"***{mob[-4:]}" if len(mob) >= 4 else "***",
            len(ticket),
            verified_at.strftime("%Y-%m-%d %H:%M:%S"),
        )
        captured = {
            "mobile": mob,
            "ticket": ticket,
            "randstr": randstr,
            "sms_sent": "1",
            "verified_at": verified_at.isoformat(timespec="seconds"),
        }
        # 同页继续：查库 → 填验证码 → 点登录（浏览器尚未关）
        if after_get_code is not None:
            more = after_get_code(page, captured)
            if isinstance(more, dict):
                return more
        return captured
    finally:
        try:
            if browser is not None:
                browser.close()
        finally:
            pw.stop()


def _fill_sms_code_on_page(page: Any, code: str) -> bool:
    """在登录页填入短信验证码；成功 True。"""
    log = get_logger("common.fnyunhao")
    sms = (code or "").strip()
    if not sms:
        return False
    last_err: Exception | None = None
    for sel in (SEL_SMS_CODE_INPUT, *SEL_SMS_CODE_INPUT_FALLBACKS):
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
            inp.fill(sms, timeout=5000, force=True)
            log.info("步骤:已填短信验证码 selector=%s code_len=%s", sel, len(sms))
            return True
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
    log.warning("步骤:填写验证码失败 err=%s", last_err)
    return False


def _click_login_on_page(page: Any) -> bool:
    """点击登录按钮。"""
    log = get_logger("common.fnyunhao")
    # 协议勾选（若有且未勾）
    try:
        boxes = page.locator("form.el-form.right-form .el-checkbox")
        if boxes.count() > 0:
            box = boxes.first
            if box.is_visible():
                cls = box.get_attribute("class") or ""
                if "is-checked" not in cls:
                    box.click(timeout=3000, force=True)
                    log.info("步骤:已勾选登录协议")
    except Exception:
        pass
    last_err: Exception | None = None
    for sel in (SEL_LOGIN_BTN, *SEL_LOGIN_BTN_FALLBACKS):
        try:
            loc = page.locator(sel)
            if loc.count() == 0:
                continue
            btn = loc.first
            if not btn.is_visible():
                continue
            btn.click(timeout=8000)
            log.info("步骤:已点登录 selector=%s", sel)
            return True
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            continue
    log.warning("步骤:点击登录失败 err=%s", last_err)
    return False


def _token_from_login_response(resp: Any) -> str:
    """从 ``/web/login`` 响应解析 JWT。"""
    try:
        body = resp.json()
    except Exception:
        body = {}
    if not isinstance(body, dict) or int(body.get("code") or 0) != 200:
        msg = body.get("msg") if isinstance(body, dict) else body
        raise FnyunhaoError(f"页面登录失败 msg={msg!r}")
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    token = str((data or {}).get("token") or "").strip()
    if not token:
        raise FnyunhaoError("页面登录成功但响应无 data.token")
    return token


def refresh_token_via_cdp(
    *,
    mobile: str | None = None,
    cdp_url: str | None = None,
    captcha_timeout_s: float | None = None,
    persist: bool = True,
) -> str:
    """完整换票：CDP 人机发码 → MySQL 抽码 → **页面填码点登录** → 落盘。

    接码时间窗：宽查 ``通过时刻−1分钟``，只采纳 ``created_at >= 通过时刻``。
    """
    log = get_logger("common.fnyunhao")
    phone = resolve_login_mobile(mobile)
    token_box: dict[str, str] = {}

    def _after_get_code(page: Any, captured: dict[str, str]) -> dict[str, str]:
        # 验证通过时刻
        verified_raw = str(captured.get("verified_at") or "").strip()
        try:
            verified_at = (
                datetime.fromisoformat(verified_raw)
                if verified_raw
                else datetime.now()
            )
        except ValueError:
            verified_at = datetime.now()
        sms_since = verified_at - timedelta(minutes=1)
        sms_not_before = verified_at - timedelta(seconds=5)
        log.info(
            "步骤:开始查库接码 phone=***%s verified_at=%s since=%s not_before=%s",
            phone[-4:] if len(phone) >= 4 else "",
            verified_at.strftime("%Y-%m-%d %H:%M:%S"),
            sms_since.strftime("%Y-%m-%d %H:%M:%S"),
            sms_not_before.strftime("%Y-%m-%d %H:%M:%S"),
        )
        try:
            sms_code = wait_mysql_sms_code(
                phone, since=sms_since, not_before=sms_not_before
            )
        except SmsCodeError as exc:
            raise FnyunhaoError(f"登录短信接码失败: {exc}") from exc
        if not sms_code:
            raise FnyunhaoError(
                f"登录短信超时未抽到码 phone=***{phone[-4:] if len(phone) >= 4 else ''} "
                f"since={sms_since.strftime('%Y-%m-%d %H:%M:%S')}。"
                "请确认 MySQL 接码表在人机通过后已写入该号新短信。"
            )
        log.info("步骤:登录短信已抽出 code_len=%s，准备页面填码登录", len(sms_code))

        if not _fill_sms_code_on_page(page, sms_code):
            raise FnyunhaoError("未找到或无法填写「请输入验证码」输入框")

        login_holder: dict[str, Any] = {}
        entry = urlsplit(page.url)
        origin = f"{entry.scheme}://{entry.netloc}"
        checked_tokens: set[str] = set()

        def _on_login(resp: Any) -> None:
            try:
                u = getattr(resp, "url", "") or ""
                if not urlsplit(u).path.rstrip("/").endswith("/web/login"):
                    return
                if resp.request.method != "POST":
                    return
                if "resp" in login_holder:
                    return
                login_holder["resp"] = resp
            except Exception:
                pass

        page.on("response", _on_login)
        try:
            if not _click_login_on_page(page):
                raise FnyunhaoError("未点到「登录」按钮")
            deadline = time.monotonic() + 60.0
            tok = ""
            while time.monotonic() < deadline:
                if "resp" in login_holder:
                    tok = _token_from_login_response(login_holder["resp"])
                    break
                # Playwright 同步 API 在等待期间派发网络事件，系统 sleep 会阻塞回调。
                page.wait_for_timeout(250)
                if "resp" in login_holder or urlsplit(page.url).path.rstrip("/") == LOGIN_PAGE_PATH:
                    continue
                # 页面已跳转时，从同源会话存储恢复漏采的令牌，必须先通过蜂鸟接口探活。
                try:
                    candidates = page.evaluate(
                        """origin => {
                            if (location.origin !== origin) return [];
                            return [localStorage, sessionStorage].flatMap(storage =>
                                ['token', 'access_token', 'accessToken', 'Admin-Token']
                                    .map(key => storage.getItem(key)).filter(Boolean));
                        }""",
                        origin,
                    )
                except Exception:
                    continue
                for candidate in candidates:
                    token = candidate.strip().strip('"').removeprefix("Bearer ").strip()
                    if not token or token in checked_tokens:
                        continue
                    checked_tokens.add(token)
                    if probe_token(token, mobile=phone):
                        tok = token
                        log.info("步骤:蜂鸟登录响应未捕获，已核验页面登录态")
                        break
                if tok:
                    break
            if not tok:
                raise FnyunhaoError("未捕获 /web/login 成功响应，页面登录态也未取得可用令牌")
        finally:
            try:
                page.remove_listener("response", _on_login)
            except Exception:
                pass

        if persist:
            path = write_token_file(tok)
            log.info(
                "步骤:蜂鸟 token 已落盘(页面登录) path=%s token=%s",
                path,
                mask_token(tok),
            )
        token_box["token"] = tok
        captured = dict(captured)
        captured["token"] = tok
        captured["via"] = "page_fill_login"
        return captured

    capture_get_code_via_cdp(
        mobile=phone,
        cdp_url=cdp_url,
        timeout_s=captcha_timeout_s,
        after_get_code=_after_get_code,
    )
    tok = str(token_box.get("token") or "").strip()
    if not tok:
        raise FnyunhaoError("页面登录未取得 token")
    return tok


def _fnyunhao_error_looks_like_network(exc: BaseException) -> bool:
    """探活失败是否更像网络/代理，而非 token 过期（避免误开 CDP 换票）。"""
    text = str(exc).lower()
    needles = (
        "ssl",
        "eof",
        "connection",
        "max retries",
        "timed out",
        "timeout",
        "proxy",
        "name or service not known",
        "getaddrinfo",
        "网络",
    )
    return any(n in text for n in needles)


def _fnyunhao_error_looks_like_auth(exc: BaseException) -> bool:
    """是否像 JWT 失效（应走 CDP 换票）。"""
    text = str(exc)
    lower = text.lower()
    if "50004" in text or "401" in text or "403" in text:
        return True
    if "token" in lower and ("无效" in text or "过期" in text or "登录" in text):
        return True
    if "疑似 FNYUNHAO_TOKEN" in text:
        return True
    return False


def _run_sync_cdp_refresh(
    *,
    mobile: str | None,
    cdp_url: str | None,
    captcha_timeout_s: float | None,
    persist: bool,
) -> str:
    """执行 CDP 换票；若当前线程已在 asyncio loop 内，改到工作线程跑 Sync Playwright。

    知识点：抖店上架/调度常在 asyncio 里调 Sync Playwright 登录页；
    同线程再 ``sync_playwright().start()`` 会报
    「using Playwright Sync API inside the asyncio loop」。
    """
    # concurrent.futures：把 Sync Playwright 丢到无事件循环的线程。
    from concurrent.futures import ThreadPoolExecutor

    # asyncio：探测「当前是否已在跑事件循环」。
    import asyncio

    def _do() -> str:
        return refresh_token_via_cdp(
            mobile=mobile,
            cdp_url=cdp_url,
            captcha_timeout_s=captcha_timeout_s,
            persist=persist,
        )

    try:
        asyncio.get_running_loop()
        in_async = True
    except RuntimeError:
        in_async = False

    if not in_async:
        return _do()

    log = get_logger("common.fnyunhao")
    log.info("步骤:检测到 asyncio loop，蜂鸟 CDP 换票改到工作线程执行")
    with ThreadPoolExecutor(max_workers=1) as pool:
        # 换票含滑块+接码，可能数分钟；不设短 timeout
        return pool.submit(_do).result()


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
    网络/代理类探活失败**不会**误触发换票（直连修复见 Client ``trust_env=False``）。
    """
    log = get_logger("common.fnyunhao")
    cli = client or FnyunhaoClient(token=token)
    current = (token if token is not None else str(cli._cfg.get("token") or "")).strip()

    if not force_refresh and current:
        # 细粒度探活：网络失败与鉴权失败分流，避免 SSL EOF 时去开 CDP
        phone = (mobile or resolve_login_mobile() or "10000000000").strip()
        try:
            cli.fetch_sms_page(phone)
            log.info(
                "步骤:蜂鸟 token 探活成功 token=%s",
                mask_token(current),
            )
            return current
        except FnyunhaoError as exc:
            if _fnyunhao_error_looks_like_network(exc) and not _fnyunhao_error_looks_like_auth(
                exc
            ):
                raise FnyunhaoError(
                    "蜂鸟云号 HTTP 网络失败（未判定 token 过期，跳过换票；"
                    "请确认可直连 fnyunhao.com，Python 请求已忽略系统代理）。"
                    f" 原始错误: {exc}"
                ) from exc
            log.info("步骤:蜂鸟 token 探活失败 err=%s", exc)
        except FnyunhaoConfigError:
            pass

    log.info("步骤:蜂鸟 token 需换票 force=%s had_token=%s", force_refresh, bool(current))
    new_tok = _run_sync_cdp_refresh(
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
