# -*- coding: utf-8 -*-
"""抖店浏览器登录 / 主页切店 —— 包内公共入口。

供上架、保活、脚本等业务复用，不要只在 ``publish`` 里各写一份。

``ensure_login`` 分支（打开登录入口页之后，按优先级）
----------------------------------------------------
0. **已停在「请选择店铺」**（填码点登录后的账户列表，尚未进主页）  
   不再填手机号，直接 ``select_account_shop``（process36）。

1. **未登录**（仍在登录页 / 有登录表单）  
   走短信登录：填手机号 → 点获取验证码（之后**可能**出滑块）→
   填验证码 → 点登录 → 若出现「请选择店铺」则选店。

2. **已直接进入账号主页**（关键元素 / Cookie / URL 判定）  
   读顶栏当前店，与执行参数 ``shop`` 比对；不是同一家则
   ``switch_shop`` 顶栏切换（process44）。

公共方法
--------
- ``ensure_login(browser, shop=...)``：上面两条分支的统一入口
- ``switch_shop(page, shop)``：仅主页切店（分支 2 的实现）
- ``logout(page)``：从当前浏览器退出并确认回到登录页
- ``on_merchant_homepage(page, cookies=...)``：是否已在账号主页

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读登录超时。
import os

# time：打开页后短等、登录轮询。
import time

# Path：Session 落盘路径。
from pathlib import Path

# typing：browser / page / 摘要。
from typing import Any

# urlsplit：仅按主机与路径识别 SSO 退登响应，忽略含临时凭据的查询串。
from urllib.parse import urlsplit

from taskhub_core.runlog import get_logger

from .login import (
    BrowserLoginError,
    cookies_indicate_logged_in,
    url_looks_like_login,
)
from .shop_switch import (
    account_shop_modal_visible,
    ensure_target_shop,
    resolve_shop_name,
    select_account_shop,
)

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from taskhub_browser.rpa import rpa_action

__all__ = [
    "ensure_login",
    "switch_shop",
    "logout",
    "on_merchant_homepage",
    "resolve_shop_name",
    "BrowserLoginError",
]

# 账号主页关键元素（对照影刀「已登录店铺」/「当前登录店铺」与顶栏店名）
_HOMEPAGE_MARKERS = (
    ".headerShopName",
    "[class*='headerShopName']",
    "[class*='HeaderShopName']",
    "#compass-shop-header",
    "[class*='shopheaderwrapper']",
    "[class*='shop-header']",
    "text=已登录店铺",
    "text=当前登录店铺",
)

# URL 形态：商家后台首页（非 passport /login）
_HOMEPAGE_URL_HINTS = (
    "/ffa/mshop",
    "/ffa/g/homepage",
    "homepage/index",
    "fxg.jinritemai.com/ffa/",
)


def logout(page: Any, *, timeout_ms: int = 60_000) -> None:
    """触发浏览器原生退登，确认 SSO 响应成功且已进入登录页。"""
    if url_looks_like_login(page.url or ""):
        return

    deadline = time.monotonic() + timeout_ms / 1000

    def remaining() -> int:
        return max(1, int((deadline - time.monotonic()) * 1000))

    def is_logout_response(response: Any) -> bool:
        url = urlsplit(response.url)
        return (
            url.hostname == "fxg-sso.jinritemai.com"
            and url.path.rstrip("/") == "/aff/logout"
            and response.request.method == "POST"
        )

    try:
        entry = page.get_by_text("退出登录", exact=True)
        # 顶栏的用户菜单可能通过悬停或点击展开。优先定位账号区域。
        for selector in ("[class*='usercenter']", "[class*='UserCenter']", ".headerShopName"):
            if entry.count() == 1 and entry.is_visible():
                break
            menu = page.locator(selector).first
            if menu.is_visible():
                rpa_action(menu.hover, timeout=min(1000, remaining()))
                if not (entry.count() == 1 and entry.is_visible()):
                    rpa_action(menu.click, timeout=min(1000, remaining()))
        if entry.count() != 1 or not entry.is_visible():
            raise BrowserLoginError("抖店账号菜单中未找到唯一可见的「退出登录」入口")

        # 先注册响应等待，再点击。Cookie 和 CSRF 由当前页面自行处理。
        with page.expect_response(is_logout_response, timeout=remaining()) as pending:
            rpa_action(entry.click, timeout=min(5000, remaining()))
            dialog = page.get_by_role("dialog").filter(has_text="退出")
            if dialog.count() == 1 and dialog.is_visible():
                for label in ("确认退出", "退出登录", "确定"):
                    confirm = dialog.get_by_role("button", name=label, exact=True)
                    if confirm.count() == 1 and confirm.is_visible():
                        rpa_action(confirm.click, timeout=min(5000, remaining()))
                        break
        if not pending.value.ok:
            raise BrowserLoginError("抖店 SSO 退登请求失败")
        page.wait_for_url(url_looks_like_login, timeout=remaining())
    except BrowserLoginError:
        raise
    except Exception as exc:
        raise BrowserLoginError("未能确认抖店 SSO 退登成功并返回登录页") from exc


def switch_shop(page: Any, shop: str) -> dict[str, Any]:
    """已登录商家主页时，按任务 ``shop`` 切换店铺（对照影刀 process44）。

    典型：打开页后已进主页，但顶栏是其他店 → 与执行参数 ``shop`` 比对后切换。

    :param page: Playwright Page（已在商家后台）
    :param shop: 目标店铺名（任务 ``shop`` 字段）
    :return: ``{ok, switched, shop, current, via, ...}``
    """
    target = (shop or "").strip()
    if not target:
        raise BrowserLoginError(
            "switch_shop 需要任务 shop / 销售店铺，或 DOUDIAN_PUBLISH_SHOP"
        )
    return ensure_target_shop(page, target)


def on_merchant_homepage(
    page: Any,
    cookies: list[dict[str, Any]] | None = None,
    *,
    timeout_ms: int = 2000,
) -> bool:
    """是否已进入抖店账号主页（分支 2 判定）。

    判定顺序（任一成立且不像登录页即可）：
    1. 顶栏/头图等**关键元素**可见（店名、已登录店铺等）
    2. Cookie 有 ``sessionid``，且 URL 像商家后台（``/ffa/...``）而非登录页
    """
    try:
        url = page.url or ""
    except Exception:  # noqa: BLE001
        url = ""
    if url_looks_like_login(url):
        return False

    for sel in _HOMEPAGE_MARKERS:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=timeout_ms):
                return True
        except Exception:  # noqa: BLE001
            continue

    cookie_ok = bool(cookies) and cookies_indicate_logged_in(list(cookies or []))
    url_ok = any(h in (url or "").lower() for h in _HOMEPAGE_URL_HINTS)
    return bool(cookie_ok and url_ok)


def _resolve_target_shop(shop: str | None) -> str:
    if not shop:
        return ""
    target = resolve_shop_name(shop, env_fallback=True)
    return target or (shop or "").strip()


def _finish_logged_in(
    browser: Any,
    page: Any,
    *,
    session_path: str | Path | None,
    target: str,
    switch_after: bool,
    branch: str,
    phone_login_summary: dict[str, Any] | None,
    sync: Any,
) -> dict[str, Any]:
    """已确认在主页：落盘 Session，再按需切店。"""
    log = get_logger("doudian.browser.auth")
    payload = sync(session_path)
    try:
        final_url = page.url or ""
    except Exception:  # noqa: BLE001
        final_url = ""
    result: dict[str, Any] = {
        "ok": True,
        "mode": "ensure_login",
        "branch": branch,
        "final_url": final_url,
        "cookie_count": len(payload.get("cookies") or []),
        "token_present": bool(payload.get("token")),
        "user_data_dir": str(getattr(browser, "user_data_dir", "") or ""),
        "profile_sync": getattr(browser, "_last_sync", None),
    }
    if phone_login_summary is not None:
        result["phone_login"] = phone_login_summary
    if switch_after and target:
        log.info(
            "步骤:主页核对任务店铺 branch=%s shop=%s",
            branch,
            target,
        )
        result["shop_switch"] = switch_shop(page, target)
    return result


def ensure_login(
    browser: Any,
    *,
    shop: str | None = None,
    phone: str | None = None,
    sms_provider: str | None = None,
    timeout_sec: float | None = None,
    poll_sec: float = 3,
    navigate: bool = True,
    session_path: str | Path | None = None,
    switch_after: bool = True,
) -> dict[str, Any]:
    """打开登录入口页后，按两条分支确保登录并可切到任务店铺。

    期望 ``browser`` 提供（``DoudianPublishBrowser`` 已具备）：
    ``page`` / ``home_url`` / ``collect_cookies()`` / ``sync_session()`` /
    ``user_data_dir``；可选 ``_last_sync``。

    分支
    ----
    1. 未登录 → 手机号 + 验证码（点获取验证码后可能有滑块）→
       需要选店则选店 → 进主页后若 ``switch_after`` 再核对 ``shop``
    2. 已进账号主页（关键元素等）→ 当前店 ≠ 任务 ``shop`` 则 ``switch_shop``

    :param shop: 执行参数 / 任务 ``shop`` / ``销售店铺``
    :param phone: 任务指定的短信登录账号，省略时由原有环境配置提供。
    :param switch_after: 已在主页时是否按 ``shop`` 切店（默认是）
    """
    log = get_logger("doudian.browser.auth")
    page = getattr(browser, "page", None)
    if page is None:
        raise BrowserLoginError("ensure_login 需要已 open 的 browser（含 page）")

    collect = getattr(browser, "collect_cookies", None)
    sync = getattr(browser, "sync_session", None)
    if not callable(collect) or not callable(sync):
        raise BrowserLoginError(
            "ensure_login 需要 browser.collect_cookies / sync_session"
        )

    if timeout_sec is None:
        raw = (os.getenv("DOUDIAN_LOGIN_TIMEOUT_SEC") or "").strip()
        timeout_sec = float(raw) if raw else 600.0

    target = _resolve_target_shop(shop)
    home_url = getattr(browser, "home_url", None) or ""

    # —— 打开登录入口（商家后台 URL；未登录会跳登录页）——
    if navigate and home_url:
        try:
            rpa_action(page.goto, home_url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:  # noqa: BLE001
            raise BrowserLoginError(f"打开登录/商家页失败: {exc}") from exc
        # 给跳转与主页关键元素一点渲染时间
        time.sleep(1.2)

    deadline = time.time() + max(1.0, float(timeout_sec))
    phone_login_done = False
    account_shop_done = False
    phone_login_summary: dict[str, Any] | None = None
    last_url = ""
    last_n = 0
    log.info(
        "步骤:ensure_login 打开入口后判定分支 timeout=%ss shop=%s",
        int(timeout_sec),
        target or "-",
    )

    while True:
        cookies = list(collect())
        last_n = len(cookies)
        try:
            last_url = page.url or ""
        except Exception:  # noqa: BLE001
            last_url = ""

        # —— 分支 0：已停在「请选择店铺」（验证码后、进主页前）——
        # 必须优先于短信登录，避免误走填手机号卡死。
        if (not account_shop_done) and account_shop_modal_visible(page, timeout_ms=1200):
            account_shop_done = True
            if not target:
                log.warning(
                    "步骤:已出现选店弹窗但未传 shop，无法自动点选，等待人工或超时"
                )
            else:
                log.info("步骤:判定已在选店页，跳过填号直接选店 shop=%s", target)
                if phone_login_summary is None:
                    phone_login_summary = {
                        "attempted": False,
                        "skipped": True,
                        "reason": "already-on-account-shop-modal",
                        "account_shop": None,
                    }
                try:
                    picked = select_account_shop(page, target)
                    phone_login_summary["account_shop"] = picked
                    # 已处理选店中间态：禁止再掉进填手机号
                    phone_login_done = True
                    log.info(
                        "步骤:选店弹窗处理结束 skipped=%s matched=%s",
                        picked.get("skipped"),
                        (picked.get("matched") or "")[:40],
                    )
                except BrowserLoginError as shop_exc:
                    phone_login_summary["account_shop_error"] = str(shop_exc)
                    log.warning("步骤:选店弹窗点选失败: %s", shop_exc)
            # 选完后继续轮询，等进主页
            time.sleep(max(0.5, float(poll_sec)))
            continue

        # —— 分支 2：关键元素 / Cookie+URL 判定已在账号主页 ——
        if on_merchant_homepage(page, cookies):
            log.info("步骤:判定已进账号主页 url=%s", (last_url or "")[:120])
            return _finish_logged_in(
                browser,
                page,
                session_path=session_path,
                target=target,
                switch_after=switch_after,
                branch="homepage",
                phone_login_summary=phone_login_summary,
                sync=sync,
            )

        # Cookie 已登录且 URL 不像登录页：视为主页就绪（元素偶发未刷出）
        if cookies_indicate_logged_in(cookies) and not url_looks_like_login(last_url):
            log.info("步骤:Cookie 已登录且非登录页，按主页处理")
            return _finish_logged_in(
                browser,
                page,
                session_path=session_path,
                target=target,
                switch_after=switch_after,
                branch="session-ready",
                phone_login_summary=phone_login_summary,
                sync=sync,
            )

        # —— 分支 1：未登录 → 短信登录（含滑块、填码后选店）——
        if not phone_login_done:
            from .phone_login import (
                ensure_phone_sms_login,
                login_controls_ready,
                login_form_visible,
                phone_login_enabled,
            )

            # 选店弹窗仍在时绝不进填号（双保险；正常已被分支 0 吃掉）
            if account_shop_modal_visible(page, timeout_ms=800):
                time.sleep(max(0.5, float(poll_sec)))
                continue

            on_login_ui = (
                url_looks_like_login(last_url)
                or login_form_visible(page)
                or login_controls_ready(page, timeout_ms=300)
            )
            if on_login_ui and phone_login_enabled(phone=phone):
                # 控件未就绪时先别硬填：等下一轮，避免「未找到输入框」后误标完成。
                if url_looks_like_login(last_url) and not (
                    login_controls_ready(page, timeout_ms=300)
                    or login_form_visible(page, timeout_ms=300)
                ):
                    log.info("步骤:已在登录 URL，等待登录控件渲染")
                    time.sleep(max(0.5, float(poll_sec)))
                    continue

                log.info("步骤:判定未登录，走短信登录流程")
                try:
                    phone_login_summary = ensure_phone_sms_login(
                        page,
                        phone=phone,
                        sms_provider=sms_provider,
                        cookies=cookies,
                        shop=target or None,
                    )
                    if (phone_login_summary.get("account_shop") or {}).get(
                        "switched"
                    ) or (phone_login_summary.get("reason") == "already-on-account-shop-modal"):
                        account_shop_done = True
                    # 只有真正走完（或明确跳过）才禁止重试；控件未找到要允许再试
                    if phone_login_summary.get("skipped") or phone_login_summary.get(
                        "code_filled"
                    ) or phone_login_summary.get("sent_code"):
                        phone_login_done = True
                    else:
                        phone_login_done = False
                    log.info(
                        "步骤:短信登录结束 sent=%s filled=%s done=%s account_shop=%s",
                        phone_login_summary.get("sent_code"),
                        phone_login_summary.get("code_filled"),
                        phone_login_done,
                        (phone_login_summary.get("account_shop") or {}).get(
                            "mode", "-"
                        ),
                    )
                except BrowserLoginError as exc:
                    err = str(exc)
                    phone_login_summary = {"attempted": True, "error": err}
                    # 输入框/填号失败：控件多半还在加载或仍停在扫码态 → 刷新后重试
                    recoverable = any(
                        key in err
                        for key in (
                            "未找到手机号输入框",
                            "填写手机号失败",
                            "未点到「发送验证码」",
                        )
                    )
                    if recoverable:
                        phone_login_done = False
                        log.warning("步骤:短信登录控件未就绪，刷新后重试: %s", exc)
                        try:
                            rpa_action(page.reload, wait_until="domcontentloaded", timeout=30_000)
                        except Exception as reload_exc:  # noqa: BLE001
                            log.warning("步骤:登录页刷新失败: %s", reload_exc)
                        time.sleep(max(1.0, float(poll_sec)))
                        continue
                    # 接码失败等：不再自动重打整段填号，转人工
                    phone_login_done = True
                    log.warning("步骤:短信登录失败，继续等待人工: %s", exc)
            elif on_login_ui:
                log.info(
                    "步骤:在登录页但未启用手机号自动登录，等待人工登录"
                )

        if time.time() >= deadline:
            raise BrowserLoginError(
                "等待登录超时：既未进入账号主页，也未完成短信登录。"
                "请完成手机号/验证码/选店后重试。"
                f" last_url={last_url!r} cookies={last_n}"
            )
        time.sleep(max(0.5, float(poll_sec)))
