# -*- coding: utf-8 -*-
"""天猫纯接口上架任务：飞书参数 → 类目/schema/传图/组表 → 草稿或正式上架。

对齐影刀 JYD-SJ101 主链业务步骤，**不点 UI 表单**。

入参
----
- ``task_param`` / ``task_params``：飞书 prepare 原样字段（或已映射字典）
- ``prepared_upstream_task_id``：网关准备下游标记；有则强制吃 ``task_param``
  （对齐 ``doudian_publish`` / ``pdd_publish``）
- ``record_id``：缺商品参数时走 ``feishu_prepare_product`` 拉单
- ``submit_mode``：``formal``（默认，立即上架）| ``warehouse_draft``（仅存草稿）
- ``update_feishu``：有 record_id 时默认回写上架状态/商品ID
- ``ensure_login`` / ``export_session``：默认开；浏览器只为拿 Cookie
- ``cat_id``：可跳过类目递归；也可写在飞书字段 ``天猫类目ID`` 等
- ``write_db``：正式上架成功后写 MySQL（默认 True；对齐抖店 / 影刀 process33）
- ``slider_retry``：提交遇滑块/x5sec 阻塞解阻后的重试次数（默认 3）
- ``anti_risk`` / ``pace``：传图张间、传图后、上架后随机等待（见 ``tmall.anti_risk``）
- ``use_probe_defaults``：仅本色刀纸联调；生产正式上架勿开
"""

from __future__ import annotations

# json：联调结果落盘 / 读 prepare 缓存。
import json

# hashlib 将店铺名称映射为固定长度文件名，避免名称中的路径字符。
from hashlib import sha256

# os：读 TMALL_SLIDER_SUBMIT_RETRY 等防风控开关。
import os

# re 将图片文件名拆成数字段和文字段，按图片序号排列。
import re

# typing：payload。
from typing import Any

# Path：素材与联调输出目录。
from pathlib import Path

# UUID 为每单素材分配目录，避免下载器复用上一单同名文件。
from uuid import uuid4

from common.envload import load_envs
from common.runlog import get_logger

from .registry import register

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from common.browser.rpa import rpa_action

JOB_NAME = "tmall_publish"
logger = get_logger(JOB_NAME)


class AutoPublishError(RuntimeError):
    """天猫任务参数有误或发布步骤失败。"""


def _platform_shop_name(value) -> str:
    """去掉管理端追加的渠道后缀，保留平台店铺原名。"""
    return str(value or "").strip().removesuffix("_天猫").rstrip()


def _account_login_phone(account) -> str:
    """短信回退手机号：phone > login_id > account_name。"""
    if not isinstance(account, dict):
        return ""
    return str(
        account.get("phone")
        or account.get("login_id")
        or account.get("account_name")
        or ""
    ).strip()


def _select_login_account(data, shop_info) -> dict:
    """按任务指定账号或本机设备绑定选出账号 dict。"""
    requested = str(data.get("account_name") or data.get("子账号") or "").strip()
    accounts = [
        a for a in (shop_info.get("accounts") or []) if isinstance(a, dict)
    ]
    if not accounts:
        if not requested and not data.get("password") and not data.get("phone"):
            raise AutoPublishError("天猫任务缺少登录账号")
        return {
            "account_name": requested
            or str(data.get("phone") or data.get("login_id") or "").strip(),
            "password": str(data.get("password") or ""),
            "phone": str(data.get("phone") or data.get("login_id") or "").strip(),
            "login_id": str(data.get("login_id") or ""),
            "enabled": True,
        }
    # 调度 Worker 注入的本机 device；缺省时回退 run_device_id（单设备列表）。
    device = data.get("_worker_device_id")
    if not device:
        run_devs = data.get("run_device_id")
        if isinstance(run_devs, list) and len(run_devs) == 1:
            device = run_devs[0]
        elif isinstance(run_devs, str) and run_devs.strip():
            device = run_devs.strip()
    eligible = [
        account
        for account in accounts
        if account.get("enabled")
        and str(account.get("account_name") or "").strip()
        and (
            not account.get("login_device_ids")
            or device in account["login_device_ids"]
        )
    ]
    by_name = {
        str(a.get("account_name") or "").strip(): a for a in eligible
    }
    if requested:
        if requested not in by_name:
            # 区分「名字对不上」与「有绑定但本机未注入/未命中」便于排障。
            all_names = {
                str(a.get("account_name") or "").strip()
                for a in accounts
                if str(a.get("account_name") or "").strip()
            }
            if requested not in all_names:
                raise AutoPublishError(
                    f"任务指定的天猫账号不在 shop_info：{requested}"
                )
            raise AutoPublishError(
                f"任务指定的天猫账号未启用或未绑定本机"
                f"（account={requested}, device={device or '-'}）"
            )
        return by_name[requested]
    if len(eligible) != 1:
        raise AutoPublishError(
            f"无法确定本机可用的唯一天猫账号（device={device or '-'}, "
            f"eligible={len(eligible)}）"
        )
    return eligible[0]


def _task_login_phone(data, shop_info):
    """兼容旧单测：返回选中账号的登录手机号。"""
    return _account_login_phone(_select_login_account(data, shop_info))


def _flag(payload, key: str, default: bool = True) -> bool:
    """payload 显式 False 才关；缺省或其它值按 default。"""
    if key not in payload:
        return default
    return bool(payload.get(key))


def _resolve_task_params(payload: dict[str, Any]) -> dict[str, Any]:
    """解析商品参数，对齐抖店 / 拼多多入参契约。

    优先级
    ------
    1. ``prepared_upstream_task_id``：上游飞书准备已装配好，**必须**吃
       ``task_param``（可回退旧键 ``task_params``）；禁止再用陈旧
       ``task_params`` 盖过上游结果，也不再二次拉飞书。
    2. 直接给 ``task_params`` / ``task_param``（手工 / CLI）。
    3. 仅有 ``record_id``：本任务内再跑一次 ``feishu_prepare_product``。
    """
    data = payload if isinstance(payload, dict) else {}
    business = data.get("task_param")
    if "task_param" in data and not isinstance(business, dict):
        raise AutoPublishError("task_param 必须是 JSON 对象")
    business = dict(business or {})

    task_params = data.get("task_params")
    if isinstance(task_params, dict):
        task_params = dict(task_params)

    # ① 网关 ack 写入的 prepared 标记：与 doudian_publish / pdd_publish 同契约。
    if data.get("prepared_upstream_task_id"):
        resolved = business or task_params
        if not isinstance(resolved, dict) or not resolved:
            raise AutoPublishError("已准备任务缺少可用的 task_param")
        return resolved

    if isinstance(task_params, dict) and task_params:
        return task_params
    if business:
        return business

    record_id = str(data.get("record_id") or "").strip()
    if not record_id:
        return {}
    from apps.feishu.prepare_product import run as prepare_run

    prepared = prepare_run(
        {
            "platform": "tmall",
            "source": {"record_id": record_id},
            "record_id": record_id,
        }
    )
    if not prepared.get("ok"):
        raise AutoPublishError(
            f"飞书 prepare 失败：{prepared.get('error') or prepared}"
        )
    task = prepared.get("task_param")
    if not isinstance(task, dict) or not task:
        raise AutoPublishError("飞书 prepare 未返回 task_param")
    return task


def _resolve_record_id(
    payload: dict[str, Any], task_params: dict[str, Any]
) -> str:
    """payload.record_id > task_param.记录id / record_id。"""
    rid = str(payload.get("record_id") or "").strip()
    if rid:
        return rid
    return str(
        task_params.get("记录id") or task_params.get("record_id") or ""
    ).strip()


def _resolve_cat_id(
    payload: dict[str, Any],
    task_params: dict[str, Any],
    mapped: dict[str, Any],
) -> str:
    """叶子类目：payload 顶层 > 飞书/映射字段 > 空（再走路径递归）。

    知识点：发布页要的是叶子 ``catId``；飞书常只有「完整类目」中文路径，
    偶发会带数字 ID（``cat_id`` / ``天猫类目ID`` 等）。优先用显式 ID，
    减少对手写 payload.cat_id 的依赖。
    """
    for source in (payload, mapped, task_params):
        if not isinstance(source, dict):
            continue
        for key in (
            "cat_id",
            "catId",
            "天猫类目ID",
            "类目ID",
            "叶子类目ID",
            "叶子类目id",
        ):
            value = str(source.get(key) or "").strip()
            if value.isdigit():
                return value
    return ""


def _run_skeleton(payload: dict[str, Any]) -> dict[str, Any]:
    """一期兼容：仅登录 + Session + 开类目页（无上架参数时）。"""
    load_envs("tmall")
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


def _normalize_freight_name(name: str) -> str:
    """运费模板名归一：去空白、统一全半角括号，便于飞书名与平台选项对齐。"""
    text = str(name or "").strip().casefold()
    for src, dst in (
        ("【", "["),
        ("】", "]"),
        ("（", "("),
        ("）", ")"),
        (" ", ""),
        ("\u3000", ""),
    ):
        text = text.replace(src, dst)
    return text


def _iter_freight_template_options(node: Any) -> list[tuple[str, str]]:
    """从 schema 节点递归收集 ``(名称, 数字ID)`` 运费模板选项。"""
    options: list[tuple[str, str]] = []
    pending: list[Any] = [node]
    while pending:
        cur = pending.pop()
        if isinstance(cur, dict):
            label = str(
                cur.get("text") or cur.get("label") or cur.get("name") or ""
            ).strip()
            value = str(cur.get("value") or cur.get("id") or "").strip()
            # 运费模板 ID 通常很长；排除「邮寄/买家承担」这类短枚举。
            if label and value.isdecimal() and len(value) >= 6:
                options.append((label, value))
            pending.extend(cur.values())
        elif isinstance(cur, list):
            pending.extend(cur)
    return options


def _freight_option_roots(schema) -> list[Any]:
    """运费选项真实挂在 components.tmExtractWay，models 里经常没有。"""
    roots: list[Any] = []
    models = schema.get("models") if isinstance(schema, dict) else None
    if isinstance(models, dict) and models.get("tmExtractWay") is not None:
        roots.append(models.get("tmExtractWay"))
    components = _schema_components(schema)
    if components.get("tmExtractWay") is not None:
        roots.append(components.get("tmExtractWay"))
    return roots


def _match_freight_template_id(
    options: list[tuple[str, str]], template_name: str
) -> str | None:
    """先精确匹配名称，再归一化匹配；必须唯一。"""
    wanted = str(template_name or "").strip()
    if not wanted:
        return None
    exact = {value for label, value in options if label == wanted}
    if len(exact) == 1:
        return exact.pop()
    if len(exact) > 1:
        raise AutoPublishError(
            f"运费模板名称「{wanted}」对应多个 ID（{', '.join(sorted(exact))}），"
            "请提供 freight_template_id"
        )
    norm = _normalize_freight_name(wanted)
    soft = {
        value
        for label, value in options
        if _normalize_freight_name(label) == norm
    }
    if len(soft) == 1:
        return soft.pop()
    if len(soft) > 1:
        raise AutoPublishError(
            f"运费模板名称「{wanted}」归一化后对应多个 ID，请提供 freight_template_id"
        )
    return None


def _fetch_freight_templates_via_api(client, schema) -> list[tuple[str, str]]:
    """SSR 选项不全时，调 ``refreshDeliveryTemplates`` 拉店铺运费模板列表。"""
    if client is None:
        return []
    g = schema.get("global") or {}
    cat_id = str(g.get("catId") or schema.get("cat_id") or "").strip()
    item_id = str(g.get("id") or g.get("itemId") or "").strip()
    publish_url = str(schema.get("publish_url") or "").strip()
    referer = publish_url or (
        f"https://sell.publish.tmall.com/tmall/publish.htm?catId={cat_id}"
        if cat_id
        else "https://sell.publish.tmall.com/tmall/publish.htm"
    )
    try:
        resp = client.post(
            "/tmall/asyncOpt.htm?optType=refreshDeliveryTemplates",
            data={
                "catId": cat_id,
                "itemId": item_id,
                "jsonBody": "{}",
            },
            headers={
                "Referer": referer,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        body = resp.json()
    except Exception as exc:  # noqa: BLE001 — 网络/解析失败交回名称匹配错误
        logger.warning("步骤:刷新运费模板列表失败 tip=%s", str(exc)[:160])
        return []
    data = body.get("data") if isinstance(body, dict) else None
    source = None
    if isinstance(data, dict):
        source = data.get("dataSource")
    if not isinstance(source, list):
        return []
    return _iter_freight_template_options(source)


def _apply_publish_freight(form, schema, *, template_name, template_id, client=None):
    """按名称匹配运费模板 ID，避免静默沿用别店默认模板。

    选项优先读 ``components.tmExtractWay``（publish.htm SSR）；找不到再调
    ``refreshDeliveryTemplates``。也可直接传 ``freight_template_id``。
    """
    extract = (schema.get("form_values") or {}).get("tmExtractWay")
    name = str(template_name or "").strip()
    tid = str(template_id or "").strip()
    if name and not tid:
        options: list[tuple[str, str]] = []
        for root in _freight_option_roots(schema):
            options.extend(_iter_freight_template_options(root))
        # 去重保序，避免同一条在 models/components 重复出现。
        dedup: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for row in options:
            if row in seen:
                continue
            seen.add(row)
            dedup.append(row)
        tid = _match_freight_template_id(dedup, name) or ""
        if not tid:
            remote = _fetch_freight_templates_via_api(client, schema)
            for row in remote:
                if row not in seen:
                    seen.add(row)
                    dedup.append(row)
            tid = _match_freight_template_id(dedup, name) or ""
        if not tid:
            sample = "、".join(label for label, _value in dedup[:8]) or "（无选项）"
            raise AutoPublishError(
                f"发布表单中无法唯一匹配运费模板「{name}」；"
                f"当前可选：{sample}。请核对名称或提供 freight_template_id"
            )
    if not tid:
        if isinstance(extract, dict):
            form["tmExtractWay"] = extract
        else:
            form.pop("tmExtractWay", None)
        return
    if not tid.isdecimal():
        raise AutoPublishError("freight_template_id 必须为数字 ID")
    # 保留 schema 的物流结构，只替换买家运费模板的 value。
    way = dict(extract) if isinstance(extract, dict) else {"value": ["2"], "etc": None}
    logistics = dict(way.get("logistics") or {"value": "1"})
    buyer = dict(logistics.get("buyer") or {"value": "1"})
    template = dict(buyer.get("template") or {})
    buyer["template"] = {**template, "value": tid}
    logistics["buyer"] = buyer
    form["tmExtractWay"] = {**way, "logistics": logistics}


def _publish_detail_paths(payload, task_params, workdir, *, download_media):
    """接收明确的详情图片路径，也可复用飞书单图下载器逐张获取详情附件。"""
    from tmall.publish.feishu_map import download_main_image

    paths = payload.get("detail_image_paths") or task_params.get("detail_image_paths") or []
    if not isinstance(paths, list) or any(not isinstance(path, str) or not path.strip() for path in paths):
        raise AutoPublishError("detail_image_paths 必须为列表，且每个路径均为非空字符串")
    attachments = task_params.get("详情图") or task_params.get("素材详情图") or []
    if paths or not attachments:
        return paths
    if not download_media or not isinstance(attachments, list):
        raise AutoPublishError("详情图需要有效附件或 detail_image_paths")
    # 每张附件用独立目录，避免同名图片覆盖后导致素材错配。
    return [
        str(download_main_image({"素材主图": [attachment]}, workdir=workdir / f"detail-{index}"))
        for index, attachment in enumerate(attachments)
    ]


def _image_order(path):
    # 偶数段是文字，奇数段是数字。相同序号用原文件名打破并列，保证顺序稳定。
    parts = re.split(r"([0-9]+)", path.name.casefold())
    return tuple(int(part) if index % 2 else part for index, part in enumerate(parts)), path.name


# 电脑主图 / 白底导购位：禁止当成 3:4 手机图写入。
_MOBILE_IMAGE_RESERVED_FIELDS = frozenset(
    {"mainImagesGroup", "guideImageGroup", "images", "descRepublicOfSell"}
)
# 字段名启发式：跨类目常见 threeToFourImages / verticalImage 等，不绑死单一 catId。
_MOBILE_IMAGE_NAME_HINTS = (
    "threetofour",
    "three_to_four",
    "3to4",
    "3_to_4",
    "verticalimage",
    "mobileimage",
    "phoneimage",
    "wirelessimage",
)


def _upload_image_refs(images):
    """上传结果 → 提交用 {url,pix,name} 列表。"""
    refs = []
    for img in images:
        if not isinstance(img, dict):
            continue
        refs.append({key: img[key] for key in ("url", "pix", "name") if key in img})
    return refs


def _looks_like_image_ref(item: Any) -> bool:
    return isinstance(item, dict) and (
        "url" in item or "pix" in item or "name" in item
    )


def _mobile_field_name_score(name: str) -> int:
    """名称命中手机/3:4 启发式时给分；越高越优先。"""
    low = str(name or "").strip().lower().replace("-", "").replace("_", "")
    if not low or name in _MOBILE_IMAGE_RESERVED_FIELDS:
        return 0
    score = 0
    if low == "threetofourimages":
        score += 100
    if "threetofour" in low:
        score += 50
    if "3to4" in low or "3_4" in str(name or "").lower():
        score += 40
    for hint in _MOBILE_IMAGE_NAME_HINTS:
        compact = hint.replace("_", "")
        if compact and compact in low:
            score += 20
            break
    return score


def _infer_mobile_value_shape(field: str, value: Any, *, known: bool = False) -> str | None:
    """推断写入形态：``list``（如 threeToFourImages）或 ``dict_images``（套 images）。

    ``known=True`` 表示字段已在 ``__fields__`` / 组件里确认存在；初值常缺省
    （不在 formValues），仍按字段名推断形态。
    """
    if isinstance(value, list):
        if not value or all(
            _looks_like_image_ref(item) or item in ("", None)
            for item in value
        ):
            return "list"
        return None
    if isinstance(value, dict) and isinstance(value.get("images"), list):
        return "dict_images"
    # schema 里常为 null / 缺键：仅按字段名推断（抓包类目多为顶层 list）。
    if value in (None, "", {}) or (known and value is None):
        score = _mobile_field_name_score(field)
        if score <= 0 and not known:
            return None
        # 名称像 Group 且非 threeToFour* 时倾向对象.images；其余默认 list。
        if "group" in field.lower() and "threetofour" not in field.lower():
            return "dict_images"
        return "list"
    return None


def _schema_components(schema) -> dict[str, Any]:
    """publish.htm 的 ``components``（字段名 → 控件配置）。"""
    window_json = schema.get("window_json") if isinstance(schema, dict) else None
    if not isinstance(window_json, dict):
        return {}
    components = window_json.get("components")
    return components if isinstance(components, dict) else {}


def _apply_sku_package_spec(schema, form, category_path):
    """看护垫按片数销售时，从当前发布页选项填入逐行 SKU 规格类型。"""
    if not category_path or category_path[-1] != "看护垫/一次性床垫":
        return

    def find_field(node, name):
        if isinstance(node, dict):
            if node.get("name") == name and node.get("label") == "规格类型":
                return node
            children = node.values()
        elif isinstance(node, list):
            children = node
        else:
            return None
        for child in children:
            result = find_field(child, name)
            if result is not None:
                return result
        return None

    # SKU 按 skuParam_<属性名> 单独提交。优先使用 SKU 列的选项。
    # 发布页只公开同 PID 的商品属性时，从该属性解析平台选项 ID。
    field = "skuParam_p-122276080"
    window = schema.get("window_json") or {}
    column = find_field(window, field)
    if column is None:
        column = find_field(window, "p-122276080")
    for row in form.get("sku") or []:
        props = row.get("props") or []
        name = str(props[0].get("text") or "").strip() if props else ""
        if not name.endswith("片") or not name[:-1].strip().isdecimal() or row.get(field):
            continue
        # 10片、20片等表示包装内片数，对应「包装规格」。选项 ID 由类目配置提供。
        option = next(
            (item for item in (column or {}).get("dataSource", [])
             if isinstance(item, dict) and item.get("text") == "包装规格"
             and item.get("value") not in (None, "") and not item.get("disabled")),
            None,
        )
        if option is None:
            raise AutoPublishError(f"SKU「{name}」的规格类型缺少可用的「包装规格」选项")
        row[field] = {"text": option["text"], "value": option["value"]}


def _component_mobile_bonus(comp: Any) -> int:
    """组件 props 出现 3:4 / simplyImages 等时加分（不依赖 formValues 初值）。"""
    if not isinstance(comp, dict):
        return 0
    props = comp.get("props") if isinstance(comp.get("props"), dict) else comp
    if not isinstance(props, dict):
        return 0
    bonus = 0
    ui_type = str(props.get("uiType") or props.get("type") or "").lower()
    if ui_type in {"simplyimages", "images", "imagegroup"}:
        bonus += 10
    rule = props.get("rule") if isinstance(props.get("rule"), dict) else {}
    upload = (
        props.get("uploadConfig")
        if isinstance(props.get("uploadConfig"), dict)
        else {}
    )
    ratio = str(
        rule.get("ratio")
        or upload.get("aspectRatio")
        or props.get("aspectRatio")
        or ""
    ).replace("：", ":").strip()
    if ratio in {"3:4", "3/4"}:
        bonus += 80
    label = str(props.get("label") or props.get("title") or "")
    low_label = label.lower().replace("：", ":")
    if "3:4" in low_label or "3比4" in label or "手机" in label:
        bonus += 40
    return bonus


def _iter_mobile_field_candidates(schema) -> list[str]:
    """汇总可能的手机图字段名：formValues ∪ __fields__ ∪ components。"""
    names: list[str] = []
    seen: set[str] = set()

    def _add(name: Any) -> None:
        text = str(name or "").strip()
        if not text or text in seen or text in _MOBILE_IMAGE_RESERVED_FIELDS:
            return
        seen.add(text)
        names.append(text)

    form_values = schema.get("form_values") or {}
    if isinstance(form_values, dict):
        for key in form_values:
            _add(key)
    fields = schema.get("fields") or []
    if isinstance(fields, (list, tuple, set)):
        for item in fields:
            if isinstance(item, dict):
                _add(item.get("name") or item.get("id") or item.get("field"))
            else:
                _add(item)
    for key, comp in _schema_components(schema).items():
        _add(key)
        if isinstance(comp, dict):
            props = comp.get("props") if isinstance(comp.get("props"), dict) else {}
            _add(props.get("name") if isinstance(props, dict) else None)
    return names


def _resolve_mobile_image_slot(schema, payload):
    """从发布 schema 解析手机 3:4 图写入目标（通用，不绑单一商品/类目）。

    优先 ``payload.mobile_image_field``；否则在 ``form_values`` / ``__fields__`` /
    ``components`` 里按字段名与 3:4 组件属性挑选（如 ``threeToFourImages``）。
    注意：该类目字段常只在 ``__fields__``，初始 ``formValues`` 没有键。
    返回 ``(field, shape, template)``；无线图位则 ``None``。
    """
    form_values = schema.get("form_values") or {}
    if not isinstance(form_values, dict):
        form_values = {}
    components = _schema_components(schema)
    explicit = str(payload.get("mobile_image_field") or "").strip()
    if explicit:
        if explicit in _MOBILE_IMAGE_RESERVED_FIELDS:
            raise AutoPublishError(
                f"mobile_image_field={explicit} 是电脑主图/白底字段，不能用于手机 3:4 图"
            )
        known = (
            explicit in form_values
            or explicit in (schema.get("fields") or [])
            or explicit in components
        )
        shape = _infer_mobile_value_shape(
            explicit, form_values.get(explicit), known=known
        )
        if not shape:
            raise AutoPublishError(
                f"mobile_image_field={explicit} 在发布表单中无法识别为图片列表"
                "（支持顶层 list，或含 images 的对象）"
            )
        return explicit, shape, form_values.get(explicit)

    ranked: list[tuple[int, str, str, Any]] = []
    for key in _iter_mobile_field_candidates(schema):
        name_score = _mobile_field_name_score(key)
        comp_bonus = _component_mobile_bonus(components.get(key))
        score = name_score + comp_bonus
        if score <= 0:
            continue
        # 仅靠弱 uiType 加分、名字完全不像手机图时跳过，避免误伤其它图位。
        if name_score <= 0 and comp_bonus < 80:
            continue
        value = form_values.get(key)
        shape = _infer_mobile_value_shape(key, value, known=True)
        if not shape:
            continue
        ranked.append((score, key, shape, value))
    if not ranked:
        return None
    ranked.sort(key=lambda row: (-row[0], row[1]))
    top_score = ranked[0][0]
    tops = [row for row in ranked if row[0] == top_score]
    if len(tops) > 1:
        names = "、".join(row[1] for row in tops)
        raise AutoPublishError(
            f"发布表单存在多个手机 3:4 图候选字段（{names}），"
            "请在任务中设置唯一的 mobile_image_field"
        )
    _score, field, shape, template = tops[0]
    return field, shape, template


# 天猫电脑主图 / 手机 3:4（threeToFourImages）站点常见上限；对齐影刀 process55[:5]。
MAX_TMALL_MAIN_IMAGES = 5


def _limit_publish_images(paths, *, limit: int = MAX_TMALL_MAIN_IMAGES, label: str = "主图"):
    """截断到类目允许张数；超限只保留排序后的前 N 张并打日志。"""
    items = list(paths or [])
    if len(items) <= limit:
        return items
    logger.warning(
        "步骤:%s超过上限 %s 张，截断为前 %s 张（原 %s 张，对齐影刀 process55）",
        label,
        limit,
        limit,
        len(items),
    )
    return items[:limit]


def _apply_mobile_images(form_values, *, field: str, shape: str, template: Any, images):
    """按探测到的形态写入手机 3:4 图，兼容 list / dict.images。"""
    # 写入前再截一次，防止上游漏截导致 CHK_IMAGE_MAX_ITEMS。
    refs = _upload_image_refs(_limit_publish_images(images, label="手机主图"))
    if shape == "list":
        form_values[field] = refs
        return
    if shape == "dict_images":
        base = dict(template) if isinstance(template, dict) else {}
        form_values[field] = {**base, "images": refs}
        return
    raise AutoPublishError(f"不支持的手机图写入形态: {shape}")


def _publish_asset_paths(payload, task_params, workdir):
    """复用影刀目录约定和仓库现有的飞书压缩包处理。"""
    # 素材表走 doudian 飞书键（DOUDIAN_FEISHU_APP_TOKEN）；调度 pkgs 可能只有 tmall。
    load_envs("doudian")
    from doudian.publish.feishu.assets import (
        AssetError, prepare_product_assets, resolve_material_zip_attachment,
    )
    from tmall.publish.feishu_map import download_main_image

    download_media = _flag(payload, "download_media", True)
    roots = {
        "main": "电脑端主图-其他素材",
        "mobile": "手机端主图-其他素材",
        "detail": "详情页切片-其他素材",
        "white": "白底图",
    }
    paths = {}
    for slot in roots:
        supplied = payload.get(f"{slot}_image_paths") or task_params.get(f"{slot}_image_paths") or []
        if not isinstance(supplied, list) or any(not isinstance(path, str) or not path.strip() for path in supplied):
            raise AutoPublishError(f"{slot}_image_paths 必须是图片路径列表")
        paths[slot] = supplied

    paths["spec"] = []
    source = dict(task_params)
    source["素材附件"] = source.get("素材附件") or source.get("素材压缩包") or source.get("素材")
    if download_media and any(source.get(key) for key in ("选择素材", "其他图片", "素材附件")):
        try:
            attachment, _ = resolve_material_zip_attachment(source)
            # 下载到任务独有目录，并固定归档名，防止附件文件名越出该目录。
            archive_source = {}
            archive_source["素材附件"] = [{**attachment, "name": "material.zip"}]
            root = prepare_product_assets(archive_source, work_dir=workdir / "archive")
        except (AssetError, OSError) as exc:
            # 必须带上底层原因：缺 DOUDIAN_FEISHU_* / 飞书权限 / 非 zip / 文件锁等，
            # 否则调度日志只剩笼统句，无法区分 VPN 与配置问题。
            raise AutoPublishError(
                f"下载或解压天猫素材包失败：{exc}"
            ) from exc
        for slot, folder in roots.items():
            if not paths[slot]:
                paths[slot] = [
                    str(path) for path in sorted((root / folder).glob("*"), key=_image_order)
                    if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
                ]
        paths["spec"] = [
            path for path in sorted((root / "规格图").rglob("*"), key=_image_order)
            if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
        ]

    if not paths["main"]:
        if not download_media:
            raise AutoPublishError("关闭素材下载时需要提供 main_image_paths")
        if any(source.get(key) for key in ("选择素材", "其他图片", "素材附件")):
            raise AutoPublishError("素材包电脑主图目录缺少图片")
        paths["main"] = [str(download_main_image(
            {"素材主图": source.get("素材主图")}, workdir=workdir / "main",
        ))]
    if not paths["detail"]:
        paths["detail"] = _publish_detail_paths(payload, task_params, workdir, download_media=download_media)
    if download_media and any(source.get(key) for key in ("选择素材", "其他图片", "素材附件")):
        # 详情使用独立图位上传，第一张取本次实际采用的电脑主图。
        cover = paths["main"][0]
        paths["detail"] = [cover, *(path for path in paths["detail"] if path != cover)]
    return paths


def _resolve_sku_image_paths(payload, task_params, skus, archive_images, workdir):
    """按规格展示名关联图片，避免按列表顺序绑错规格。"""
    from tmall.publish.feishu_map import download_main_image

    names = [sku["name"].strip() for sku in skus]
    explicit = payload.get("sku_image_paths") or task_params.get("sku_image_paths")
    product_images = task_params.get("规格图") or {}
    if isinstance(product_images, list):
        named = {}
        for attachment in product_images:
            if not isinstance(attachment, dict) or not attachment.get("name"):
                raise AutoPublishError("飞书规格图附件缺少文件名，无法匹配规格")
            name = Path(attachment["name"]).stem.strip()
            if name in named and name in names:
                raise AutoPublishError(f"规格「{name}」匹配到多张同名图片")
            named[name] = attachment
        product_images = {name: value for name, value in named.items() if name in names}
    if not isinstance(product_images, dict) or (explicit is not None and not isinstance(explicit, dict)):
        raise AutoPublishError("sku_image_paths 必须按规格名称映射图片路径")
    if explicit and any(name not in names for name in explicit):
        raise AutoPublishError("sku_image_paths 包含未选中或不存在的规格")

    by_name = {}
    for path in archive_images:
        by_name.setdefault(path.stem.strip(), []).append(path)
    unused_count = sum(len(paths) for name, paths in by_name.items() if name not in names)
    if unused_count:
        logger.info("步骤:忽略与当前上架规格不匹配的素材包规格图 count=%s", unused_count)
    output = {}
    for index, sku in enumerate(skus):
        name = names[index]
        raw = sku.get("raw") or {}
        source = (explicit or {}).get(name) or raw.get("_spec_path") or raw.get("规格图") or raw.get("规格图片") or product_images.get(name)
        if not source and by_name.get(name):
            matches = by_name[name]
            if len(matches) != 1:
                raise AutoPublishError(f"规格「{name}」在素材包内有多张同名图片")
            source = str(matches[0])
        if not source:
            continue
        if names.count(name) != 1:
            raise AutoPublishError(f"规格名称「{name}」重复，无法安全绑定图片")
        if isinstance(source, str):
            output[name] = source
            continue
        attachments = source if isinstance(source, list) else [source]
        if not _flag(payload, "download_media", True) or len(attachments) != 1:
            raise AutoPublishError(f"规格「{name}」需要一张飞书图片附件或本地路径")
        output[name] = str(download_main_image(
            {"素材主图": attachments}, workdir=workdir / f"sku-{index}",
        ))
    return output


def _bind_uploaded_sku_images(form_values, images):
    """按发布页 1655.js 的图片控件格式填写规格选项与对应 SKU 行。"""
    if not images:
        return
    props = form_values.get("customSaleProp") or []
    if len(props) != 1:
        raise AutoPublishError("规格图绑定当前只支持单层自定义规格")
    items = {item["text"]: item for item in props[0]["items"]}
    rows = {row["props"][0]["text"]: row for row in form_values.get("sku") or []}
    for name, image in images.items():
        if name not in items or name not in rows or not image.get("url"):
            raise AutoPublishError(f"规格「{name}」缺少可绑定的表单项或上传结果")
        # 平台规格选项用 img/pix，独立 SKU 图片列则用 skuPicture 数组。
        item = items[name]
        row = rows[name]
        item.update(img=image["url"], pix=image.get("pix") or "")
        row["props"][0].update(img=item["img"], pix=item["pix"])
        row["skuPicture"] = [
            {key: image[key] for key in ("url", "pix", "name", "fileId") if key in image}
        ]


def _validate_publish_image_ratio(paths, *, width_ratio, height_ratio, label):
    """读取真实像素尺寸，按整数交叉相乘校验比例，避免扩展名或浮点误差。"""
    import cv2  # imdecode 解析图片，返回的 shape 含宽高。
    import numpy as np  # fromfile 读取中文路径，供 OpenCV 解码。

    for index, path in enumerate(paths, start=1):
        try:
            data = np.fromfile(path, dtype=np.uint8)
            image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
        except (OSError, cv2.error):
            image = None
        if image is None:
            raise AutoPublishError(f"{label}第 {index} 张无法读取")
        height, width = image.shape[:2]
        if width * height_ratio != height * width_ratio:
            raise AutoPublishError(f"{label}第 {index} 张为 {width}×{height}，需要 {width_ratio}:{height_ratio}")


def _check_required_publish_attrs(schema, form):
    """仅检查发布表单明确标为必填的属性，避免等到提交才报告漏填。"""
    missing = []
    for block in ("keyProp", "bindProp", "itemProp"):
        values = form.get(block) or {}
        for field in schema.get(block) or []:
            if not field.get("required") or not field.get("id"):
                continue
            value = values.get(field["id"])
            # 枚举控件的外层对象可以存在，但没有选项 value 时仍未填写。
            if isinstance(value, dict) and "value" in value:
                value = value["value"]
            if isinstance(value, str):
                value = value.strip()
            if value in (None, "", [], {}):
                missing.append(field.get("label") or field["id"])
    if missing:
        raise AutoPublishError("发布表单缺少必填属性：" + "、".join(missing))


def _shop_session_path(shop):
    """按店铺隔离 Session，沿用仓库忽略规则，文件只在本地保存。"""
    from tmall.client import DEFAULT_SESSION_PATH

    key = sha256(shop.encode("utf-8")).hexdigest()
    return DEFAULT_SESSION_PATH.with_name(f"{key}.tmall_session.json")


def _try_cached_publish_client(session_path):
    """已核验店铺归属的缓存仍需在线探活，过期时交回浏览器登录。"""
    from requests import RequestException  # 连接或 HTTP 请求失败时回退到正常登录流程。
    from tmall.client import TmallClient
    from tmall.publish import PublishError
    from tmall.publish.category import list_category_children

    if not session_path.is_file():
        return None
    client = TmallClient()
    try:
        client.load_session(session_path)
        list_category_children(client)
    except (OSError, ValueError, KeyError, TypeError, RequestException, PublishError) as exc:
        logger.info("步骤:本地店铺 Session 未通过探活，重新获取会话 type=%s", type(exc).__name__)
        return None
    return client


def _write_warehouse_draft_note(record_id, item_id):
    """草稿没有公开商品链接，只更新飞书备注，保留原有上架字段。"""
    from common.taskhub.lease import ensure_lease
    from tmall.publish.feishu_writeback import build_tmall_feishu_loader

    remark = "天猫仓库草稿已保存，未正式上架"
    if item_id:
        remark += f"（草稿 ID：{item_id}）"
    for _ in range(3):
        # 每次写入前确认任务仍有效，取消后的任务不能继续覆盖备注。
        ensure_lease()
        try:
            loader = build_tmall_feishu_loader()
            loader.client.update_record(
                loader.app_token, loader.product_table, record_id, {"备注": remark},
            )
            return {"ok": True, "status": "仓库草稿", "fields": ["备注"], "record_id": record_id}
        except Exception as exc:
            warning = str(exc)
    return {"ok": False, "warning": f"草稿备注回写失败: {warning}"}


def _run_publish(payload: dict[str, Any]) -> dict[str, Any]:
    """纯接口主链：映射 → Session → 类目 → schema → 传图 → 组表 → 草稿/正式。"""
    load_envs("tmall")
    from tmall.browser import BrowserLoginError, ensure_login as do_ensure_login
    from tmall.browser.runtime import launch_tmall_page
    from tmall.client import TmallClient
    from tmall.publish import (
        PublishError,
        ai_category_submit,
        build_form_values,
        fetch_publish_schema,
        map_prepare_to_publish,
        publish_formal,
        publish_to_warehouse_draft,
        resolve_leaf_cat_id,
        upload_main_image,
        upload_white_bg_image,
    )
    from tmall.publish.feishu_writeback import item_detail_url, write_publish_result
    from tmall.publish.spec_db import DbError, write_one_published_to_db

    raw_shop = payload.get("shop_info")
    shop_info = raw_shop if isinstance(raw_shop, dict) else {}
    shop = _platform_shop_name(shop_info.get("name") or payload.get("shop"))
    # 缺省模式与恩零的天猫应用配置一致。显式指定草稿时仍保留草稿行为。
    submit_mode = str(payload.get("submit_mode") or "formal").strip()
    if submit_mode not in {"warehouse_draft", "formal"}:
        raise AutoPublishError(
            f"未知 submit_mode={submit_mode!r}，仅支持 warehouse_draft|formal"
        )
    is_formal = submit_mode == "formal"
    if not shop:
        raise AutoPublishError("天猫上架任务需要提供目标店铺名称")

    task_params = _resolve_task_params(payload)
    record_id = _resolve_record_id(payload, task_params)
    if (
        payload.get("force_republish") is not True
        and str((task_params or {}).get("上架状态") or "") == "已上架"
    ):
        logger.info("步骤:跳过 已上架")
        return {
            "ok": True,
            "skipped": True,
            "shop": shop,
            "report": {
                "skipped": True,
                "ok": ["已上架，跳过"],
                "warn": [],
                "block": [],
            },
        }
    existing_id = str((task_params or {}).get("商品ID") or "").strip()
    if (
        payload.get("force_republish") is not True
        and existing_id.isdigit()
        and int(existing_id) > 0
    ):
        logger.info("步骤:已有商品ID=%s，未重新提交", existing_id)
        feishu = None
        if record_id and _flag(payload, "update_feishu", True):
            from tmall.publish.feishu_writeback import write_publish_result

            feishu = write_publish_result(
                record_id,
                ok=False,
                item_id=existing_id,
                submit_mode="formal",
                error="已有商品ID但未确认在售，未重新提交",
            )
        return {
            "ok": False,
            "skipped": True,
            "shop": shop,
            "feishu": feishu,
            "report": {
                "skipped": True,
                "reconciled": True,
                "ok": [],
                "warn": [],
                "block": ["已有商品ID但未确认在售，未重新提交"],
            },
        }
    do_feishu = _flag(payload, "update_feishu", bool(record_id))
    # 对齐抖店 write_db：仅正式上架成功后落 MySQL；草稿默认不写。
    do_write_db = _flag(payload, "write_db", True)
    workdir = Path(payload.get("media_dir") or "logs/tmall_publish_media") / uuid4().hex
    use_probe_defaults = _flag(payload, "use_probe_defaults", False)

    try:
        mapped = map_prepare_to_publish(
            task_params,
            workdir=workdir,
            download_media=False,  # 素材由发布编排统一下载和校验。
            use_probe_defaults=use_probe_defaults,
        )
    except PublishError as exc:
        raise AutoPublishError(str(exc)) from None

    for tip in mapped.get("defaults_used") or []:
        logger.info("步骤:映射缺省 %s", tip)
    logger.info(
        "步骤:映射完成 title=%s cat=%s brand=%s sku0=%s mode=%s",
        mapped.get("title"),
        mapped.get("category_path"),
        mapped.get("brand"),
        (mapped.get("skus") or [None])[0],
        submit_mode,
    )

    do_login = _flag(payload, "ensure_login", True)
    do_export = _flag(payload, "export_session", True)

    session_path = _shop_session_path(shop)
    cached_client = _try_cached_publish_client(session_path)

    account_name = None
    password = None
    phone = None
    if do_login and cached_client is None:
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
        logger.info(
            "步骤:登录方式 preference=%s account=%s has_password=%s has_phone=%s",
            "password" if str(password).strip() else "sms",
            account_name or "-",
            bool(str(password).strip()),
            bool(phone),
        )

    login: dict[str, Any] = {"skipped": True}
    session_info: dict[str, Any] = {"skipped": True}
    need_browser_for_auth = cached_client is None and (do_login or do_export)
    browser_shop = ""
    pending_session = None
    if cached_client is not None:
        # 文件只在浏览器会话的店铺名称核验后写入。在线表单若另有店名，仍以它校验。
        browser_shop = shop
        login = {"ok": True, "already_logged_in": True, "source": "shop_session"}
        session_info = {"ok": True, "path": str(session_path), "reused": True}
        logger.info("步骤:复用目标店铺已验证的 Session，跳过打开浏览器")
    publish_result: dict[str, Any] = {"ok": False}
    result: dict[str, Any] = {"ok": False}

    try:
        if need_browser_for_auth:
            with launch_tmall_page(cdp_url=payload.get("cdp_url")) as page:
                if do_login:
                    login = do_ensure_login(
                        page,
                        account_name=account_name,
                        password=password,
                        phone=phone,
                    )
                    logger.info("步骤:登录 %s", login)
                if do_export:
                    # 从准备导出 Cookie 的同一浏览器上下文读取店铺，而不是从任务参数推断。
                    if not os.getenv("TMALL_SHOP_INFO_PATH", "").strip():
                        browser_shop = _current_qianniu_shop(page)
                    pending_session = session_path.with_name(f".pending-{uuid4().hex}.tmall_session.json")
                    try:
                        session_info = _capture_publish_session(page, session_path=pending_session)
                    except PublishError as probe_exc:
                        tip = str(probe_exc)
                        need_cred_login = any(
                            hint in tip
                            for hint in (
                                "需要重新凭证登录",
                                "出现登录表单",
                                "跳到登录页且出现",
                            )
                        )
                        # 仅当发布站真正露出登录表单时才 force 千牛/账密；
                        # sessionExpired 已在 _capture 内做 SSO 沉降重试，勿空等千牛框。
                        if not (need_cred_login and do_login and (password or phone)):
                            raise
                        logger.warning(
                            "步骤:发布站出现登录墙，同页重新凭证登录 tip=%s",
                            tip[:180],
                        )
                        login = do_ensure_login(
                            page,
                            account_name=account_name,
                            password=password,
                            phone=phone,
                            force_login=True,
                        )
                        logger.info("步骤:强制重登 %s", login)
                        browser_shop = (
                            "" if os.getenv("TMALL_SHOP_INFO_PATH", "").strip() else _current_qianniu_shop(page)
                        )
                        session_info = _capture_publish_session(page, session_path=pending_session)

        client = cached_client or TmallClient()
        if cached_client is None:
            client.load_session(pending_session)

        cat_id = _resolve_cat_id(payload, task_params, mapped)
        cat_resolved: dict[str, Any]
        if cat_id:
            cat_resolved = {
                "cat_id": cat_id,
                "path_names": mapped.get("category_path"),
                "source": "explicit",
            }
        else:
            cat_resolved = resolve_leaf_cat_id(
                client, mapped.get("category_path") or []
            )
            cat_id = cat_resolved["cat_id"]
        logger.info(
            "步骤:类目 cat_id=%s source=%s path=%s",
            cat_id,
            cat_resolved.get("source") or "resolve",
            cat_resolved.get("path") or cat_resolved.get("path_names"),
        )

        brand = str(mapped.get("brand") or "").strip()
        brand_id = str(payload.get("brand_id") or task_params.get("brand_id") or "").strip()
        if brand_id and not brand_id.isdecimal():
            raise AutoPublishError("brand_id 必须是数字 ID")
        brand_value = int(brand_id) if brand_id else (129665155 if brand == "哇爱" else None)
        publish_url_hint = None
        if _flag(payload, "ai_category_submit", True):
            try:
                leaf = cat_resolved.get("leaf") or {}
                path_nodes = cat_resolved.get("path") or []
                id_path = []
                for node in path_nodes:
                    if isinstance(node, dict) and node.get("id") is not None:
                        try:
                            id_path.append(int(node["id"]))
                        except (TypeError, ValueError):
                            pass
                ai = ai_category_submit(
                    client,
                    cat_id=cat_id,
                    category_name=str(
                        leaf.get("name")
                        or (mapped.get("category_path") or ["商品"])[-1]
                    ),
                    path_names=list(mapped.get("category_path") or []),
                    id_path=id_path or None,
                    brand_value=brand_value,
                    brand_text=brand or "商品",
                    outer_hint=str(
                        (mapped.get("raw") or {}).get("链接编号")
                        or task_params.get("链接编号")
                        or ""
                    ).strip(),
                )
                publish_url_hint = ai.get("link")
                logger.info(
                    "步骤:ai/submit link=%s…", str(publish_url_hint or "")[:100]
                )
            except PublishError as ai_exc:
                logger.warning("步骤:ai/submit 跳过（%s），改裸开 publish.htm", ai_exc)

        schema = fetch_publish_schema(
            client, cat_id, publish_url=publish_url_hint
        )
        logger.info(
            "步骤:schema fields=%s itemId=%s",
            len(schema.get("fields") or []),
            (schema.get("global") or {}).get("id"),
        )
        _verify_publish_shop(client, schema, shop, browser_shop=browser_shop)
        logger.info("步骤:当前天猫会话与任务店铺一致")
        if pending_session is not None:
            # 只缓存通过店铺核验的会话。原子替换，避免另一 Worker 读到半写入文件。
            pending_session.replace(session_path)
            pending_session = None
            session_info = {**session_info, "path": str(session_path)}
        publish_url = schema.get("publish_url")
        asset_paths = _publish_asset_paths(payload, task_params, workdir)
        # 电脑 / 手机主图均截到 5：产妇卫生巾等类目 threeToFourImages 上限 5，
        # 影刀 process55 对两边都是 [:5]；此前只截电脑会导致 CHK_IMAGE_MAX_ITEMS。
        main_paths = _limit_publish_images(asset_paths["main"], label="电脑主图")
        detail_paths = asset_paths["detail"]
        mobile_paths = _limit_publish_images(asset_paths["mobile"], label="手机主图")
        if _flag(payload, "require_mobile_images", False) and not mobile_paths:
            raise AutoPublishError("当前任务要求手机主图，请提供 3:4 手机素材")
        _validate_publish_image_ratio(main_paths, width_ratio=1, height_ratio=1, label="电脑主图")
        _validate_publish_image_ratio(mobile_paths, width_ratio=3, height_ratio=4, label="手机主图")
        # 手机 3:4：按 schema 自动探测字段（如 threeToFourImages 顶层 list），
        # 也可显式 mobile_image_field；无图位且未强制 require 时跳过。
        mobile_slot = _resolve_mobile_image_slot(schema, payload)
        if mobile_paths and mobile_slot is None:
            raise AutoPublishError(
                "已提供手机主图，但发布表单未识别到 3:4 图字段；"
                "请确认类目 schema，或设置 mobile_image_field"
            )
        if mobile_slot is not None and not mobile_paths:
            logger.info(
                "步骤:发布表单有手机图字段 %s（%s）但未提供素材，跳过写入",
                mobile_slot[0],
                mobile_slot[1],
            )
            mobile_slot = None
        if not detail_paths:
            raise AutoPublishError("天猫发布表单需要独立详情图，请提供飞书详情图或 detail_image_paths")
        sku_paths = _resolve_sku_image_paths(
            payload, task_params, mapped.get("skus") or [], asset_paths["spec"], workdir,
        )
        _validate_publish_image_ratio(sku_paths.values(), width_ratio=1, height_ratio=1, label="规格图")
        freight = {}
        _apply_publish_freight(
            freight,
            schema,
            template_name=str(mapped.get("freight_name") or "").strip(),
            template_id=str(
                payload.get("freight_template_id")
                or task_params.get("freight_template_id")
                or ""
            ).strip(),
            client=client,
        )

        # 节奏防风控：张间 / 传图后 / 上架后（对齐抖店；配置 TMALL_* / payload.anti_risk）。
        from tmall.anti_risk import (
            load_pace_config,
            looks_like_slider_challenge,
            punish_url_of,
            sleep_after_publish,
            sleep_after_uploads,
            sleep_between_uploads,
            wait_for_human_slider_unblock,
        )

        pace_raw = payload.get("anti_risk")
        if not isinstance(pace_raw, dict):
            pace_raw = payload.get("pace")
        pace_cfg = load_pace_config(pace_raw if isinstance(pace_raw, dict) else None)

        # 所有上传共用既有图间等待。按电脑、透明素材、手机、详情顺序组织。
        uploads = [("main", path) for path in main_paths]
        uploads.append(("white", (asset_paths["white"] or main_paths)[0]))
        uploads += [("mobile", path) for path in mobile_paths] + [("detail", path) for path in detail_paths]
        uploads += [("spec", path) for path in sku_paths.values()]
        images = {"main": [], "white": [], "mobile": [], "detail": [], "spec": []}
        for index, (slot, path) in enumerate(uploads):
            uploaded = (
                upload_white_bg_image(client, path, referer=str(publish_url or ""), side=800)
                if slot == "white" else upload_main_image(client, path, referer=str(publish_url or ""))
            )
            images[slot].append(uploaded)
            sleep_between_uploads(pace_cfg, index=index, total=len(uploads), log=logger)
        image = images["main"][0]
        detail_images = images["detail"]
        mapped = {**mapped, "main_images": images["main"][1:], "white_bg_image": images["white"][0]}
        logger.info("步骤:素材上传完成 电脑=%s 手机=%s 详情=%s", len(main_paths), len(mobile_paths), len(detail_paths))
        sleep_after_uploads(pace_cfg, is_formal=is_formal, log=logger)

        form_values = build_form_values(
            schema,
            mapped,
            image=image,
            detail_images=detail_images,
            brand_value=brand_value,
            shelf_to_warehouse=not is_formal,
        )
        brand_option = (form_values.get("keyProp") or {}).get("p-20000") or {}
        if brand_id and (not isinstance(brand_option, dict) or str(brand_option.get("value")) != brand_id):
            raise AutoPublishError("发布表单返回的品牌 ID 与任务指定 brand_id 不一致")
        _bind_uploaded_sku_images(form_values, dict(zip(sku_paths, images["spec"], strict=True)))
        _apply_sku_package_spec(schema, form_values, mapped.get("category_path"))
        _check_required_publish_attrs(schema, form_values)
        if mobile_slot is not None:
            mobile_field, mobile_shape, mobile_template = mobile_slot
            _apply_mobile_images(
                form_values,
                field=mobile_field,
                shape=mobile_shape,
                template=mobile_template,
                images=images["mobile"],
            )
            logger.info(
                "步骤:手机主图已写入 field=%s shape=%s count=%s",
                mobile_field,
                mobile_shape,
                len(images["mobile"]),
            )
        form_values.pop("tmExtractWay", None)
        form_values.update(freight)
        schema_for_submit = {
            k: v for k, v in schema.items() if k not in {"window_json"}
        }
        # 防风控：提交若命中 x5sec/滑块则阻塞等人，解阻后有限次重试（对齐抖店）。

        do_preview = _flag(payload, "preview_draft", True)
        if sku_paths:
            from tmall.publish.draft import preview_draft

            # 规格图写入后必须通过平台预检，确保结构被当前类目接受再提交。
            sku_preview = preview_draft(client, schema_for_submit, form_values)
            if not sku_preview.get("ok"):
                errors = json.dumps(sku_preview.get("formError") or {}, ensure_ascii=False)
                raise AutoPublishError("规格图表单预检未通过：" + errors[:400])
            logger.info("步骤:规格图绑定及表单预检通过 count=%s", len(sku_paths))
            do_preview = False

        try:
            max_slider_rounds = int(
                payload.get("slider_retry")
                or os.getenv("TMALL_SLIDER_SUBMIT_RETRY", "3")
                or "3"
            )
        except (TypeError, ValueError):
            max_slider_rounds = 3
        max_slider_rounds = max(1, min(max_slider_rounds, 8))
        from common.taskhub.lease import ensure_lease

        for slider_round in range(max_slider_rounds):
            ensure_lease()
            if is_formal:
                publish_result = publish_formal(
                    client,
                    schema_for_submit,
                    form_values,
                    do_preview=do_preview,
                )
            else:
                publish_result = publish_to_warehouse_draft(
                    client,
                    schema_for_submit,
                    form_values,
                    do_preview=do_preview,
                )
            if publish_result.get("ok"):
                break
            if not looks_like_slider_challenge(publish_result):
                break
            reason = (
                f"上架提交命中滑块/x5sec "
                f"(round={slider_round + 1}/{max_slider_rounds})"
            )
            logger.warning("步骤:%s", reason)
            wait_for_human_slider_unblock(
                reason=reason,
                punish_url=punish_url_of(publish_result),
            )
            # 人工过码后 Cookie 可能已变：重新 load 本地 Session 再打一次。
            try:
                # 使用该任务已验证的店铺 Session，禁止读其他店铺的公共文件。
                client.load_session(session_path)
            except Exception:  # noqa: BLE001
                pass
            # 预检已在首轮打过；重试只打正式/草稿提交，避免重复 preview。
            do_preview = False
        logger.info(
            "步骤:提交 ok=%s status=%s channel=%s itemId=%s mode=%s",
            publish_result.get("ok"),
            publish_result.get("status"),
            publish_result.get("channel"),
            publish_result.get("itemId"),
            submit_mode,
        )
        # 正式成功：回报前随机等待，降低「刚上架立刻下一动作」的特征。
        sleep_after_publish(
            pace_cfg,
            ok=bool(publish_result.get("ok")),
            is_formal=is_formal,
            log=logger,
        )

        cap = dict(mapped.get("capability") or {})
        skus = mapped.get("skus") or []
        sku_n = len(skus) if isinstance(skus, list) else 0
        cap.update(
            {
                "sku_mode": "multi" if sku_n > 1 else "single",
                "submit_mode": submit_mode,
                "multi_sku": sku_n > 1,
                "sku_count": sku_n,
                "formal_submit": is_formal,
            }
        )
        result = {
            "ok": bool(publish_result.get("ok")),
            "shop": shop,
            "status": publish_result.get("status"),
            "submit_mode": submit_mode,
            "login": login,
            "session": session_info,
            "mapped": {
                "title": mapped.get("title"),
                "category_path": mapped.get("category_path"),
                "brand": mapped.get("brand"),
                "freight_name": mapped.get("freight_name"),
                "defaults_used": mapped.get("defaults_used"),
                "use_probe_defaults": mapped.get("use_probe_defaults"),
                "sku0": (skus or [None])[0],
                "sku_count": sku_n,
            },
            "capability": cap,
            "category": {
                "cat_id": cat_id,
                "path": cat_resolved.get("path"),
                "source": cat_resolved.get("source") or "walk",
            },
            "upload": {
                "source": image.get("source"),
                "url": image.get("url"),
                "pix": image.get("pix"),
                "size": image.get("size"),
            },
            "draft": {
                "ok": publish_result.get("ok"),
                "itemId": publish_result.get("itemId"),
                "channel": publish_result.get("channel"),
                "formError": publish_result.get("formError"),
                "preview_ok": (publish_result.get("preview") or {}).get("ok"),
                "submit": {
                    k: publish_result.get("submit", {}).get(k)
                    for k in (
                        "ok",
                        "globalMessage",
                        "formError",
                        "channel",
                        "http_status",
                        "form_sample",
                        "error_preview",
                    )
                },
            },
        }

        item_id = str(publish_result.get("itemId") or "").strip() or None
        if is_formal and result["ok"] and not item_id:
            # 无商品 ID 一律按失败处理，不再写虚构的「已提交待核验」。
            submit_blob = publish_result.get("submit") or {}
            missing_msg = (
                "正式提交返回 success，但响应中未解析到商品 ID"
                f"（successUrl={submit_blob.get('successUrl') or '-'}）"
            )
            result["ok"] = False
            result["status"] = "数据异常"
            result["draft"]["ok"] = False
            result["draft"]["formError"] = missing_msg
            publish_result = dict(publish_result)
            publish_result["ok"] = False
            publish_result["formError"] = missing_msg
            logger.error("步骤:%s", missing_msg)
        if do_feishu and record_id:
            if result["ok"] and not is_formal:
                feishu_out = _write_warehouse_draft_note(record_id, item_id)
            else:
                feishu_out = write_publish_result(
                    record_id,
                    ok=bool(result["ok"]),
                    item_id=item_id,
                    submit_mode=submit_mode,
                    error=None
                    if result["ok"]
                    else json.dumps(
                        {
                            "formError": publish_result.get("formError"),
                            "preview": (publish_result.get("submit") or {}).get(
                                "error_preview"
                            ),
                        },
                        ensure_ascii=False,
                    )[:300],
                )
            result["feishu"] = feishu_out
            logger.info(
                "步骤:回写飞书 record_id=%s ok=%s status=%s",
                record_id,
                feishu_out.get("ok"),
                feishu_out.get("status") or feishu_out.get("warning"),
            )

        # 影刀 process33：正式上架成功后写「抖音上架商品链接表」+「上架规格信息表」。
        # 复用抖店 spec_db（common.db）；写库失败只记 warn，不改上架结论。
        if (
            do_write_db
            and is_formal
            and result.get("ok")
            and item_id
        ):
            try:
                # 店铺字段以任务注入为准，避免飞书旧「销售店铺」盖过本店。
                db_product = dict(task_params)
                if shop:
                    db_product["销售店铺"] = shop
                    db_product.setdefault("shop", shop)
                channel = (
                    shop_info.get("channel")
                    or payload.get("channel")
                    or db_product.get("销售渠道")
                    or "天猫"
                )
                db_product["销售渠道"] = channel
                db_stats = write_one_published_to_db(
                    db_product,
                    product_link=item_detail_url(item_id) or "",
                )
                result["db"] = db_stats
                logger.info(
                    "步骤:本单写库完成 products=%s specs=%s 链接编号=%s",
                    db_stats.get("products"),
                    db_stats.get("specs"),
                    db_product.get("链接编号") or "-",
                )
            except DbError as exc:
                result["db"] = {"ok": False, "warning": str(exc)}
                logger.warning("步骤:本单写库失败（不阻断）: %s", exc)

        out_path = Path(
            payload.get("result_path") or "logs/tmall_publish_result.json"
        )
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        result["result_path"] = str(out_path)

        if not result["ok"]:
            label = "正式上架失败" if is_formal else "仓库草稿失败"
            raise AutoPublishError(
                label
                + "："
                + json.dumps(
                    {
                        "formError": publish_result.get("formError"),
                        "channel": publish_result.get("channel"),
                        "preview": (publish_result.get("submit") or {}).get(
                            "error_preview"
                        ),
                    },
                    ensure_ascii=False,
                )[:800]
            )
        return result
    except (PublishError, AutoPublishError) as exc:
        # 比例和字段预检也写回飞书。提交结果已回写的失败保留原先的错误明细。
        if do_feishu and record_id and "draft" not in result:
            try:
                result["feishu"] = write_publish_result(
                    record_id,
                    ok=False,
                    item_id=None,
                    submit_mode=submit_mode,
                    error=str(exc)[:300],
                )
            except Exception as write_exc:  # noqa: BLE001
                logger.warning("步骤:失败回写飞书未完成 %s", write_exc)
        raise AutoPublishError(str(exc)) from None
    except BrowserLoginError as exc:
        raise AutoPublishError(str(exc)) from None
    finally:
        if pending_session is not None:
            pending_session.unlink(missing_ok=True)


def run(payload):
    """有 task_param/task_params/record_id/prepared → 上架主链；否则一期骨架。"""
    load_envs("tmall")
    payload = payload if isinstance(payload, dict) else {}
    has_product = bool(
        payload.get("prepared_upstream_task_id")
        or (isinstance(payload.get("task_params"), dict) and payload.get("task_params"))
        or (isinstance(payload.get("task_param"), dict) and payload.get("task_param"))
        or str(payload.get("record_id") or "").strip()
    )
    if payload.get("skeleton_only") or not has_product:
        return _run_skeleton(payload)
    return _run_publish(payload)


register(JOB_NAME, run, replace=True)
