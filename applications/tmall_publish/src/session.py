"""天猫上架模块。核对当前店铺并采集会话，阻止跨店操作。"""

from __future__ import annotations

from typing import Any  # 标注来自平台的动态字段。
import os  # 读取设备配置。
from taskhub_browser.rpa import rpa_action
from .base import (
    AutoPublishError,
    logger,
)
from .inputs import (
    _account_login_phone,
    _flag,
    _platform_shop_name,
    _select_login_account,
)


def _run_skeleton(payload: dict[str, Any]) -> dict[str, Any]:
    """一期兼容：仅登录 + Session + 开类目页（无上架参数时）。"""
    raw_shop = payload.get("shop_info")
    shop_info = raw_shop if isinstance(raw_shop, dict) else {}
    shop = _platform_shop_name(shop_info.get("name") or payload.get("shop"))

    do_login = _flag(payload, "ensure_login", True)
    do_export = _flag(payload, "export_session", True)
    do_open = _flag(payload, "open_category_page", True)

    account_name = None
    password = None
    phone = None
    if do_login:
        account = _select_login_account(payload, shop_info)
        account_name = str(account.get("account_name") or "").strip()
        password = str(
            payload.get("password")
            if payload.get("password") not in (None, "")
            else account.get("password") or ""
        )
        phone = _account_login_phone(account)
        if not str(password).strip() and not phone:
            raise AutoPublishError("天猫任务缺少登录密码或手机号")

    if not do_login and not do_export and not do_open:
        return {
            "ok": True,
            "shop": shop,
            "login": {"skipped": True},
            "session": {"skipped": True},
            "category_page": {"skipped": True},
        }

    from tmall.browser import BrowserLoginError, ensure_login as do_ensure_login
    from tmall.browser.runtime import launch_tmall_page
    from tmall.publish import (
        PublishError,
        export_session_from_page,
        open_category_page,
    )

    login = {"skipped": True}
    session = {"skipped": True}
    category_page = {"skipped": True}

    try:
        with launch_tmall_page(cdp_url=payload.get("cdp_url")) as page:
            if do_login:
                login = do_ensure_login(
                    page,
                    account_name=account_name,
                    password=password,
                    phone=phone,
                )
            if do_export:
                session = export_session_from_page(page)
            if do_open:
                category_page = open_category_page(page)
    except PublishError as exc:
        raise AutoPublishError(str(exc)) from None
    except BrowserLoginError as exc:
        raise AutoPublishError(str(exc)) from None

    return {
        "ok": True,
        "shop": shop,
        "login": login,
        "session": session,
        "category_page": category_page,
    }


def _probe_publish_category_api(page, *, referer: str) -> None:
    """用与当前页共享 Cookie 的 page.request 打发布站类目接口。"""
    from tmall.client import CATEGORY_CHILDREN_PATH, DEFAULT_API_BASE
    from tmall.publish import PublishError
    from tmall.publish.category_page import url_looks_like_login

    response = None
    try:
        response = page.request.get(
            DEFAULT_API_BASE + CATEGORY_CHILDREN_PATH,
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": referer},
            timeout=15_000,
        )
        if url_looks_like_login(response.url):
            raise PublishError("发布站类目响应跳转登录页")
        try:
            body = response.json()
        except ValueError:
            raise PublishError("发布站类目响应不是 JSON") from None
        if isinstance(body, dict) and (body.get("sessionExpired") or body.get("loginUrl")):
            raise PublishError("发布站类目响应 sessionExpired")
        if not response.ok or not isinstance(body, dict) or not body.get("success"):
            raise PublishError(
                f"浏览器发布站类目探活失败（HTTP {response.status}）"
            )
    finally:
        if response is not None:
            response.dispose()


def _capture_publish_session(page, *, session_path=None):
    """千牛登录后进入发布站，等 SSO 沉降，探活通过后再导出 Cookie。

    知识点：myseller 登录成功 ≠ sell.publish 立刻可用。需打开发布域触发
    SSO；首次 asyncOpt 常 sessionExpired，刷新/再等一轮往往即可，不必重登千牛。
    """
    from tmall.client import TmallClient
    from tmall.publish import PublishError, export_session_from_page
    from tmall.publish.category import list_category_children
    from tmall.publish.category_page import (
        open_category_page,
        url_looks_like_login,
        url_on_publish_host,
    )
    from tmall.browser.phone_login import login_form_visible

    last_err: Exception | None = None
    for attempt in range(1, 4):
        logger.info(
            "步骤:打开天猫发布类目页，等待发布站登录态（SSO attempt=%s/3）",
            attempt,
        )
        try:
            category_page = open_category_page(page)
        except PublishError as exc:
            last_err = exc
            # 掉到登录页：有登录框则交给外层账密；否则短暂等待再试。
            if "登录页" in str(exc) or url_looks_like_login(str(getattr(page, "url", ""))):
                if login_form_visible(page):
                    raise PublishError(
                        "发布站跳到登录页且出现登录表单，需要重新凭证登录"
                    ) from exc
            page.wait_for_timeout(2000)
            continue

        # SSO / Set-Cookie 沉降：首次进发布域常未写完票。
        try:
            page.wait_for_timeout(2000 if attempt == 1 else 1500)
        except Exception:  # noqa: BLE001
            pass
        if attempt >= 2:
            try:
                rpa_action(page.reload, wait_until="domcontentloaded", timeout=30_000)
                page.wait_for_timeout(1500)
            except Exception:  # noqa: BLE001
                pass
            final = str(getattr(page, "url", "") or "")
            if url_looks_like_login(final):
                last_err = PublishError("发布站刷新后跳到登录页")
                continue
            if not url_on_publish_host(final):
                last_err = PublishError(f"发布站刷新后离开发布域：{final[:160]}")
                continue
            category_page = {"ok": True, "url": final}

        try:
            _probe_publish_category_api(page, referer=category_page["url"])
            last_err = None
            break
        except PublishError as exc:
            last_err = exc
            logger.warning(
                "步骤:发布站浏览器探活未过 attempt=%s tip=%s",
                attempt,
                str(exc)[:160],
            )
            continue

    if last_err is not None:
        raise last_err

    export_options = {"session_path": session_path} if session_path is not None else {}
    session = export_session_from_page(page, **export_options)
    logger.info(
        "步骤:导出最新发布站 Session %s cookies=%s domains=%s",
        session.get("path"),
        session.get("cookie_n"),
        session.get("cookie_domains"),
    )
    # HTTP 探活必须在关页前做：导出过滤若丢 tmall.com 票，这里会立刻失败，
    # 便于重试导出/SSO，而不是关页后再炸「未上架」。
    probe_client = TmallClient()
    probe_client.load_session(**({"path": session_path} if session_path is not None else {}))
    try:
        list_category_children(probe_client)
    except PublishError as http_exc:
        tip = str(http_exc)
        if "sessionExpired" not in tip and "loginUrl" not in tip:
            raise
        # 再导一次（此时页上 Cookie 可能已补齐），仍失败则明确归因。
        logger.warning(
            "步骤:HTTP Session 探活失败，重新导出后再试 tip=%s", tip[:160]
        )
        session = export_session_from_page(page, **export_options)
        logger.info(
            "步骤:二次导出 Session cookies=%s domains=%s",
            session.get("cookie_n"),
            session.get("cookie_domains"),
        )
        probe_client = TmallClient()
        probe_client.load_session(**({"path": session_path} if session_path is not None else {}))
        try:
            list_category_children(probe_client)
        except PublishError as http_exc2:
            raise PublishError(
                "浏览器发布站探活已通过，但导出 Cookie 的 HTTP 客户端仍 "
                f"sessionExpired（常见原因：Session 丢掉 .tmall.com 票）。"
                f" detail={str(http_exc2)[:180]}"
            ) from http_exc2
    logger.info("步骤:浏览器及 HTTP Session 探活通过（类目一级）")
    return session


def _current_qianniu_shop(page):
    """读取千牛工作台店铺信息请求实际渲染的名称。"""
    # Playwright TimeoutError 表示店铺组件未出现。交给发布站核验决定是否拦截。
    from playwright.sync_api import TimeoutError

    from tmall.browser.phone_login import LOGIN_URL, on_qianniu_homepage

    if not on_qianniu_homepage(page):
        rpa_action(page.goto, LOGIN_URL, wait_until="domcontentloaded", timeout=30_000)
    if not on_qianniu_homepage(page):
        return ""
    # 工作台 qnWorkbench 0.2.34 的店铺组件从 shop.info.get 取 data.result.shopName。
    # CSS module 后缀会变，使用组件名匹配，并拒绝多个不同的可见店名。
    names = page.locator('[class*="shopName--"]:visible')
    try:
        names.first.wait_for(state="visible", timeout=12_000)
    except TimeoutError:
        return ""
    values = {value.strip() for value in names.all_inner_texts() if value.strip()}
    return next(iter(values)) if len(values) == 1 else ""


def _verify_publish_shop(client, schema, expected_shop, *, browser_shop=''):
    """以同一个 HTTP 会话查询的店铺名称为准，避免用千牛账号昵称代替店铺。"""
    models = schema.get("models") or {}
    window = schema.get("window_json") or {}
    global_model = models.get("global") or window.get("global") or {}
    candidates = (global_model, global_model.get("shopInfo"), models.get("shopInfo"))
    info_path = (os.getenv("TMALL_SHOP_INFO_PATH") or "").strip()
    if info_path:
        # 店铺信息接口因页面版本而异。仅接受发布站相对路径，避免把登录态请求发往外站。
        if not info_path.startswith("/") or info_path.startswith("//") or "\\" in info_path:
            raise AutoPublishError("TMALL_SHOP_INFO_PATH 必须是发布站相对路径")
        try:
            response = client.get(info_path)
            response.raise_for_status()
            body = response.json()
        except (ValueError, OSError):
            raise AutoPublishError("读取当前天猫店铺信息失败") from None
        if not isinstance(body, dict):
            raise AutoPublishError("天猫店铺信息响应格式无效")
        data = body.get("data") or {}
        candidates = (body, data, data.get("shopInfo") if isinstance(data, dict) else None)

    names = {
        value.strip()
        for candidate in candidates if isinstance(candidate, dict)
        for value in (candidate.get("shopName"),)
        if isinstance(value, str) and value.strip()
    }
    if not names and not info_path and browser_shop:
        names = {browser_shop}
    if len(names) != 1:
        raise AutoPublishError("发布表单和当前千牛工作台均未提供可核验的唯一店铺名称")
    # 管理端可在店铺登记名末尾追加渠道标记，千牛返回的是平台原名。
    actual_shop = next(iter(names))
    if _platform_shop_name(expected_shop) != _platform_shop_name(actual_shop):
        raise AutoPublishError("当前天猫会话所属店铺与任务指定店铺不同")
