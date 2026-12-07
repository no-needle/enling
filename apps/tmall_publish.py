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


def _verify_publish_shop(client, schema, expected_shop):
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
    if len(names) != 1:
        raise AutoPublishError("当前天猫会话未返回唯一店铺名称，无法核验目标店铺")
    if expected_shop not in names:
        raise AutoPublishError("当前天猫会话所属店铺与任务指定店铺不同")


def _apply_publish_freight(form, schema, *, template_name, template_id):
    """按名称匹配发布表单给出的选项，避免静默使用另一店铺的默认模板。"""
    extract = (schema.get("form_values") or {}).get("tmExtractWay")
    model = (schema.get("models") or {}).get("tmExtractWay") or {}
    if template_name and not template_id:
        pending = [model]
        matches = set()
        # 表单组件可把选项嵌在 props 下，逐层查找精确匹配的名称及数字 ID。
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                label = str(node.get("text") or node.get("label") or node.get("name") or "").strip()
                value = str(node.get("value") or node.get("id") or "").strip()
                if label == template_name and value.isdecimal():
                    matches.add(value)
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
        if len(matches) != 1:
            raise AutoPublishError("发布表单中无法唯一匹配指定运费模板，请核对名称或提供 freight_template_id")
        template_id = matches.pop()
    if not template_id:
        if isinstance(extract, dict):
            form["tmExtractWay"] = extract
        else:
            form.pop("tmExtractWay", None)
        return
    if not template_id.isdecimal():
        raise AutoPublishError("freight_template_id 必须为数字 ID")
    # 保留 schema 的物流结构，只替换买家运费模板的 value。
    way = dict(extract) if isinstance(extract, dict) else {"value": ["2"], "etc": None}
    logistics = dict(way.get("logistics") or {"value": "1"})
    buyer = dict(logistics.get("buyer") or {"value": "1"})
    template = dict(buyer.get("template") or {})
    buyer["template"] = {**template, "value": template_id}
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


def _publish_asset_paths(payload, task_params, workdir):
    """复用影刀目录约定和仓库现有的飞书压缩包处理。"""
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

    source = dict(task_params)
    source["素材附件"] = source.get("素材附件") or source.get("素材压缩包") or source.get("素材")
    if download_media and any(source.get(key) for key in ("选择素材", "其他图片", "素材附件")):
        try:
            attachment, _ = resolve_material_zip_attachment(source)
            # 下载到任务独有目录，并固定归档名，防止附件文件名越出该目录。
            archive_source = {
                key: source.get(key) for key in ("主图首图-电脑", "主图首图-手机", "详情页首图")
            }
            archive_source["素材附件"] = [{**attachment, "name": "material.zip"}]
            root = prepare_product_assets(archive_source, work_dir=workdir / "archive")
        except (AssetError, OSError) as exc:
            raise AutoPublishError("下载或解压天猫素材包失败，请检查飞书附件及目录结构") from exc
        for slot, folder in roots.items():
            if not paths[slot]:
                paths[slot] = [
                    str(path) for path in sorted((root / folder).glob("*"), key=_image_order)
                    if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
                ]
        if any(path.is_dir() and "规格图" in path.name and any(path.iterdir()) for path in root.rglob("*")):
            raise AutoPublishError("素材包含规格图，当前类目的规格图提交结构尚未确认")

    if not paths["main"]:
        if not download_media:
            raise AutoPublishError("关闭素材下载时需要提供 main_image_paths")
        first = source.get("主图首图-电脑")
        paths["main"] = [str(download_main_image(
            {**source, "素材主图": first or source.get("素材主图")}, workdir=workdir / "main",
        ))]
    if not paths["detail"]:
        paths["detail"] = _publish_detail_paths(payload, task_params, workdir, download_media=download_media)
    return paths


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


def _write_pending_verification(record_id):
    """记录平台已接受提交，但商品 ID 未确认，保留原有商品 ID 和链接。"""
    from tmall.publish.feishu_writeback import build_tmall_feishu_loader

    status = "已提交待核验"
    remark = "天猫返回正式提交成功，但未返回商品 ID。请先在商品管理核验，勿直接重发。"
    try:
        loader = build_tmall_feishu_loader()
    except Exception:
        return {"ok": False, "warning": "无法初始化天猫飞书回写，请人工核验商品"}
    try:
        loader.update_publish_status(record_id, status=status, remark=remark)
        return {"ok": True, "status": status}
    except Exception:
        # 各店铺的飞书状态选项可能不同。状态写不进去时仍把待核验提示写入备注。
        try:
            loader.client.update_record(loader.app_token, loader.product_table, record_id, {"备注": remark})
        except Exception:
            return {"ok": False, "warning": "无法回写待核验状态或备注，请人工核验商品"}
        return {"ok": True, "warning": "已记录待核验备注，请检查飞书状态列是否支持已提交待核验"}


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
    shop = str(shop).strip()
    if not shop:
        raise AutoPublishError("天猫上架任务需要提供目标店铺名称")

    task_params = _resolve_task_params(payload)
    record_id = _resolve_record_id(payload, task_params)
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
        _verify_publish_shop(client, schema, shop)
        logger.info("步骤:当前天猫会话与任务店铺一致")
        publish_url = schema.get("publish_url")
        asset_paths = _publish_asset_paths(payload, task_params, workdir)
        main_paths = asset_paths["main"][:5]
        detail_paths = asset_paths["detail"]
        mobile_paths = asset_paths["mobile"]
        if _flag(payload, "require_mobile_images", False) and not mobile_paths:
            raise AutoPublishError("当前任务要求手机主图，请提供 3:4 手机素材")
        _validate_publish_image_ratio(main_paths, width_ratio=1, height_ratio=1, label="电脑主图")
        _validate_publish_image_ratio(mobile_paths, width_ratio=3, height_ratio=4, label="手机主图")
        mobile_field = str(payload.get("mobile_image_field") or "").strip()
        mobile_template = (schema.get("form_values") or {}).get(mobile_field)
        if mobile_paths and (
            mobile_field in {"mainImagesGroup", "guideImageGroup"}
            or not isinstance(mobile_template, dict)
            or not isinstance(mobile_template.get("images"), list)
        ):
            raise AutoPublishError("手机主图需要目标类目已确认的 mobile_image_field，且字段须包含 images 列表")
        if is_formal and not detail_paths:
            raise AutoPublishError("正式上架需要独立详情图，请提供飞书详情图或 detail_image_paths")
        if (
            task_params.get("规格图") or payload.get("sku_image_paths")
            or any(
                isinstance(sku.get("raw"), dict) and (sku["raw"].get("规格图") or sku["raw"].get("规格图片") or sku["raw"].get("_spec_path"))
                for sku in mapped.get("skus") or []
            )
        ):
            raise AutoPublishError("检测到规格图，当前 API 未确认规格图提交结构，请使用影刀流程")
        freight = {}
        _apply_publish_freight(
            freight, schema, template_name=str(mapped.get("freight_name") or "").strip(),
            template_id=str(payload.get("freight_template_id") or task_params.get("freight_template_id") or "").strip(),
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
        images = {"main": [], "white": [], "mobile": [], "detail": []}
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
        _check_required_publish_attrs(schema, form_values)
        if mobile_paths:
            form_values[mobile_field] = {
                **mobile_template,
                "images": [
                    {key: img[key] for key in ("url", "pix", "name") if key in img}
                    for img in images["mobile"]
                ],
            }
        form_values.pop("tmExtractWay", None)
        form_values.update(freight)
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
        if is_formal and result["ok"] and not item_id:
            # 平台可能已经发布。保留成功回报，避免调度器把该单视为可直接重试的失败。
            result["status"] = "已提交，待核验"
            result["needs_verification"] = True
            if do_feishu and record_id:
                result["feishu"] = _write_pending_verification(record_id)
            logger.warning(
                "步骤:平台返回成功但缺少商品 ID，等待人工核验；飞书=%s",
                result.get("feishu") or "未启用回写或未提供记录 ID",
            )
            return result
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
