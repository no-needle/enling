# -*- coding: utf-8 -*-
"""天猫纯接口上架任务：飞书参数 → 类目/schema/传图/组表 → 仓库草稿。

对齐影刀 JYD-SJ101 主链业务步骤，**不点 UI 表单**。本轮验收默认
``shelfTime.type=2`` + ``submit.htm?submitType=draft``；正式上架另开阶段。

入参
----
- ``task_params``：飞书 prepare 原样字段（或已映射字典）
- ``record_id``：缺 task_params 时走 ``feishu_prepare_product`` 拉单
- ``ensure_login`` / ``export_session``：默认开；浏览器只为拿 Cookie / 必要时页内 XHR
- ``open_category_page``：骨架兼容；有上架参数时默认关，改走纯接口
- ``cat_id``：可跳过类目递归（联调直传叶子）
"""

from __future__ import annotations

# json：联调结果落盘 / 读 prepare 缓存。
import json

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
    device = data.get("_worker_device_id")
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
            raise AutoPublishError("任务指定的天猫账号未启用或未绑定本机")
        return by_name[requested]
    if len(eligible) != 1:
        raise AutoPublishError("无法确定本机可用的唯一天猫账号")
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
    """task_params > task_param > record_id 拉飞书。"""
    for key in ("task_params", "task_param"):
        raw = payload.get(key)
        if isinstance(raw, dict) and raw:
            return raw
    record_id = str(payload.get("record_id") or "").strip()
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


def _run_warehouse_draft(payload: dict[str, Any]) -> dict[str, Any]:
    """纯接口主链：映射 → 登录 Session → 类目 → schema → 传图 → 组表 → 草稿。"""
    load_envs("tmall")
    from tmall.browser import BrowserLoginError, ensure_login as do_ensure_login
    from tmall.browser.runtime import launch_tmall_page
    from tmall.client import TmallClient
    from tmall.publish import (
        PublishError,
        build_form_values,
        export_session_from_page,
        fetch_publish_schema,
        map_prepare_to_publish,
        publish_to_warehouse_draft,
        resolve_leaf_cat_id,
        upload_main_image,
    )

    raw_shop = payload.get("shop_info")
    shop_info = raw_shop if isinstance(raw_shop, dict) else {}
    shop = shop_info.get("name") or payload.get("shop") or ""

    task_params = _resolve_task_params(payload)
    workdir = Path(payload.get("media_dir") or "logs/tmall_publish_media")
    try:
        mapped = map_prepare_to_publish(
            task_params,
            workdir=workdir,
            download_media=_flag(payload, "download_media", True),
        )
    except PublishError as exc:
        raise AutoPublishError(str(exc)) from None

    for tip in mapped.get("defaults_used") or []:
        logger.info("步骤:映射缺省 %s", tip)
    logger.info(
        "步骤:映射完成 title=%s cat=%s brand=%s",
        mapped.get("title"),
        mapped.get("category_path"),
        mapped.get("brand"),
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

    login: dict[str, Any] = {"skipped": True}
    session_info: dict[str, Any] = {"skipped": True}
    # 浏览器**只**用于登录/导出 Cookie；上架主链默认纯 Session，不点页面。
    need_browser_for_auth = do_login or do_export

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
                    session_info = export_session_from_page(page)
                    logger.info("步骤:导出 Session %s", session_info.get("path"))

        client = TmallClient()
        client.load_session()

        cat_id = str(payload.get("cat_id") or "").strip()
        cat_resolved: dict[str, Any]
        if cat_id:
            cat_resolved = {
                "cat_id": cat_id,
                "path_names": mapped.get("category_path"),
                "source": "payload",
            }
        else:
            cat_resolved = resolve_leaf_cat_id(
                client, mapped.get("category_path") or []
            )
            cat_id = cat_resolved["cat_id"]
        logger.info("步骤:类目 cat_id=%s path=%s", cat_id, cat_resolved.get("path"))

        schema = fetch_publish_schema(client, cat_id)
        logger.info(
            "步骤:schema fields=%s itemId=%s",
            len(schema.get("fields") or []),
            (schema.get("global") or {}).get("id"),
        )
        publish_url = schema.get("publish_url")

        main_path = (mapped.get("media") or {}).get("main_path")
        if not main_path:
            raise AutoPublishError("映射结果缺少主图路径")
        image = upload_main_image(
            client, main_path, referer=str(publish_url or "")
        )
        logger.info(
            "步骤:传图 source=%s url=%s…",
            image.get("source"),
            str(image.get("url") or "")[:80],
        )

        form_values = build_form_values(schema, mapped, image=image)
        schema_for_submit = {
            k: v for k, v in schema.items() if k not in {"window_json"}
        }
        draft_result = publish_to_warehouse_draft(
            client,
            schema_for_submit,
            form_values,
            do_preview=_flag(payload, "preview_draft", True),
        )
        logger.info(
            "步骤:草稿 ok=%s status=%s channel=%s itemId=%s",
            draft_result.get("ok"),
            draft_result.get("status"),
            draft_result.get("channel"),
            draft_result.get("itemId"),
        )

        result = {
            "ok": bool(draft_result.get("ok")),
            "shop": shop,
            "status": draft_result.get("status"),
            "login": login,
            "session": session_info,
            "mapped": {
                "title": mapped.get("title"),
                "category_path": mapped.get("category_path"),
                "brand": mapped.get("brand"),
                "freight_name": mapped.get("freight_name"),
                "defaults_used": mapped.get("defaults_used"),
                "sku0": (mapped.get("skus") or [None])[0],
            },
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
                "ok": draft_result.get("ok"),
                "itemId": draft_result.get("itemId"),
                "channel": draft_result.get("channel"),
                "formError": draft_result.get("formError"),
                "preview_ok": (draft_result.get("preview") or {}).get("ok"),
                "submit": {
                    k: draft_result.get("submit", {}).get(k)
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
            raise AutoPublishError(
                "仓库草稿失败："
                + json.dumps(
                    {
                        "formError": draft_result.get("formError"),
                        "channel": draft_result.get("channel"),
                        "preview": (draft_result.get("submit") or {}).get(
                            "error_preview"
                        ),
                    },
                    ensure_ascii=False,
                )[:800]
            )
        return result
    except PublishError as exc:
        raise AutoPublishError(str(exc)) from None
    except BrowserLoginError as exc:
        raise AutoPublishError(str(exc)) from None


def run(payload):
    """有 task_params/record_id → 仓库草稿；否则走一期骨架。"""
    load_envs("tmall")
    payload = payload if isinstance(payload, dict) else {}
    has_product = bool(
        (isinstance(payload.get("task_params"), dict) and payload.get("task_params"))
        or (isinstance(payload.get("task_param"), dict) and payload.get("task_param"))
        or str(payload.get("record_id") or "").strip()
    )
    # 显式 skeleton_only 强制旧路径。
    if payload.get("skeleton_only") or not has_product:
        return _run_skeleton(payload)
    return _run_warehouse_draft(payload)


register(JOB_NAME, run, replace=True)
