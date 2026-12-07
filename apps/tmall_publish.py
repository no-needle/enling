# -*- coding: utf-8 -*-
"""天猫纯接口上架任务：飞书参数 → 类目/schema/传图/组表 → 草稿或正式上架。

对齐影刀 JYD-SJ101 主链业务步骤，**不点 UI 表单**。

入参
----
- ``task_param`` / ``task_params``：飞书 prepare 原样字段（或已映射字典）
- ``prepared_upstream_task_id``：网关准备下游标记；有则强制吃 ``task_param``
  （对齐 ``doudian_publish`` / ``pdd_publish``）
- ``record_id``：缺商品参数时走 ``feishu_prepare_product`` 拉单
- ``submit_mode``：``warehouse_draft``（默认）| ``formal``（立即上架）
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

# os：读 TMALL_SLIDER_SUBMIT_RETRY 等防风控开关。
import os

# typing：payload。
from typing import Any

# Path：素材与联调输出目录。
from pathlib import Path

from common.envload import load_envs
from common.runlog import get_logger

from .registry import register

JOB_NAME = "tmall_publish"
logger = get_logger(JOB_NAME)


class AutoPublishError(RuntimeError):
    """天猫任务参数有误或发布步骤失败。"""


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
    shop = shop_info.get("name") or payload.get("shop") or ""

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


def _capture_publish_session(page):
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
                page.reload(wait_until="domcontentloaded", timeout=30_000)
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

    session = export_session_from_page(page)
    logger.info(
        "步骤:导出最新发布站 Session %s cookies=%s domains=%s",
        session.get("path"),
        session.get("cookie_n"),
        session.get("cookie_domains"),
    )
    # HTTP 探活必须在关页前做：导出过滤若丢 tmall.com 票，这里会立刻失败，
    # 便于重试导出/SSO，而不是关页后再炸「未上架」。
    probe_client = TmallClient()
    probe_client.load_session()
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
        session = export_session_from_page(page)
        logger.info(
            "步骤:二次导出 Session cookies=%s domains=%s",
            session.get("cookie_n"),
            session.get("cookie_domains"),
        )
        probe_client = TmallClient()
        probe_client.load_session()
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
    shop = shop_info.get("name") or payload.get("shop") or ""
    submit_mode = str(payload.get("submit_mode") or "warehouse_draft").strip()
    if submit_mode not in {"warehouse_draft", "formal"}:
        raise AutoPublishError(
            f"未知 submit_mode={submit_mode!r}，仅支持 warehouse_draft|formal"
        )
    is_formal = submit_mode == "formal"

    task_params = _resolve_task_params(payload)
    record_id = _resolve_record_id(payload, task_params)
    do_feishu = _flag(payload, "update_feishu", bool(record_id))
    # 对齐抖店 write_db：仅正式上架成功后落 MySQL；草稿默认不写。
    do_write_db = _flag(payload, "write_db", True)
    workdir = Path(payload.get("media_dir") or "logs/tmall_publish_media")
    use_probe_defaults = _flag(payload, "use_probe_defaults", False)

    try:
        mapped = map_prepare_to_publish(
            task_params,
            workdir=workdir,
            download_media=_flag(payload, "download_media", True),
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
        logger.info(
            "步骤:登录方式 preference=%s account=%s has_password=%s has_phone=%s",
            "password" if str(password).strip() else "sms",
            account_name or "-",
            bool(str(password).strip()),
            bool(phone),
        )

    login: dict[str, Any] = {"skipped": True}
    session_info: dict[str, Any] = {"skipped": True}
    need_browser_for_auth = do_login or do_export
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
                    try:
                        session_info = _capture_publish_session(page)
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
                        session_info = _capture_publish_session(page)

        client = TmallClient()
        client.load_session()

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
                brand = str(mapped.get("brand") or "").strip()
                brand_value = 129665155 if brand == "哇爱" else None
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
        publish_url = schema.get("publish_url")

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

        main_path = (mapped.get("media") or {}).get("main_path")
        if not main_path:
            raise AutoPublishError("映射结果缺少主图路径")
        # 当前主链至少 2 张：主图 + 透明素材；张间随机等待（最后一张不等）。
        upload_total = 2
        image = upload_main_image(
            client, main_path, referer=str(publish_url or "")
        )
        logger.info(
            "步骤:传图 source=%s url=%s…",
            image.get("source"),
            str(image.get("url") or "")[:80],
        )
        sleep_between_uploads(
            pace_cfg, index=0, total=upload_total, log=logger
        )
        white = upload_white_bg_image(
            client, main_path, referer=str(publish_url or ""), side=800
        )
        mapped = dict(mapped)
        mapped["white_bg_image"] = white
        logger.info(
            "步骤:透明素材图 url=%s… pix=%s",
            str(white.get("url") or "")[:80],
            white.get("pix"),
        )
        sleep_after_uploads(pace_cfg, is_formal=is_formal, log=logger)

        form_values = build_form_values(
            schema,
            mapped,
            image=image,
            shelf_to_warehouse=not is_formal,
        )
        schema_for_submit = {
            k: v for k, v in schema.items() if k not in {"window_json"}
        }
        # 防风控：提交若命中 x5sec/滑块则阻塞等人，解阻后有限次重试（对齐抖店）。

        do_preview = _flag(payload, "preview_draft", True)
        try:
            max_slider_rounds = int(
                payload.get("slider_retry")
                or os.getenv("TMALL_SLIDER_SUBMIT_RETRY", "3")
                or "3"
            )
        except (TypeError, ValueError):
            max_slider_rounds = 3
        max_slider_rounds = max(1, min(max_slider_rounds, 8))
        for slider_round in range(max_slider_rounds):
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
                client.load_session()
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
        if do_feishu and record_id:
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
    except PublishError as exc:
        if do_feishu and record_id:
            try:
                result["feishu"] = write_publish_result(
                    record_id,
                    ok=False,
                    item_id=None,
                    submit_mode=submit_mode,
                    error=str(exc)[:300],
                )
            except Exception:  # noqa: BLE001
                pass
        raise AutoPublishError(str(exc)) from None
    except BrowserLoginError as exc:
        raise AutoPublishError(str(exc)) from None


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
