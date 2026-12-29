"""天猫上架模块。串联登录、商品准备、提交和回写，保持草稿与正式提交的行为差异。"""

from __future__ import annotations

from typing import Any  # 标注来自平台的动态字段。
import time  # 读取店铺上传冷却期限。
from pathlib import Path  # 在设备本地定位素材和会话。
import os  # 读取设备配置。
from uuid import uuid4  # 每个商品使用独立工作目录。
import json  # 读写本地联调报告。
from .base import (
    AutoPublishError,
    logger,
)
from .inputs import (
    _account_login_phone,
    _flag,
    _platform_shop_name,
    _resolve_cat_id,
    _resolve_record_id,
    _resolve_task_params,
    _select_login_account,
)
from .session import (
    _capture_publish_session,
    _current_qianniu_shop,
    _run_skeleton,
    _verify_publish_shop,
)
from .freight import (
    _apply_publish_freight,
)
from .images import (
    _apply_mobile_images,
    _apply_sku_package_spec, _log_publish_sku_schema,
    _bind_uploaded_sku_images,
    _limit_publish_images,
    _publish_asset_paths,
    _resolve_mobile_image_slot,
    _resolve_sku_image_paths,
    _validate_publish_image_ratio,
)
from .validation import (
    _check_required_publish_attrs,
    _shop_session_path,
    _try_cached_publish_client,
    _write_warehouse_draft_note,
)


def _upload_publish_asset(client, path, *, referer, slot):
    """上传单张素材。平台要求验证时停止，交由商家在官方页面处理。"""
    from tmall.publish import PublishError
    from tmall.publish.upload import (
        UploadValidationError,
        make_square_image,
        upload_image_local,
        upload_image_stream,
    )

    prepared = make_square_image(path, side=800) if slot == "white" else path

    try:
        uploaded = upload_image_stream(client, prepared, referer=referer)
    except UploadValidationError:
        # 平台已经要求用户验证，不能把 uploadImage 当作普通回退继续打。
        raise
    except PublishError:
        try:
            uploaded = upload_image_local(client, prepared, referer=referer)
        except UploadValidationError:
            # 完整处罚 URL / ret 在异常对象里，由上传循环统一落盘并转人工。
            raise
    if slot == "white":
        uploaded.update(pix="800x800", local_square=str(prepared))
    return uploaded


def _upload_risk_state_path(session_path):
    """与店铺 Session 同目录、同 hash 前缀的上传风控冷却状态。"""
    path = Path(session_path)
    return path.with_name(path.stem + ".upload_risk.json")


def _active_upload_risk_block(session_path, *, now=None):
    """返回仍在冷却期内的上传风控状态；过期、缺失或损坏都按无阻塞处理。"""
    path = _upload_risk_state_path(session_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    try:
        blocked_until = float(data.get("blocked_until") or 0)
    except (AttributeError, TypeError, ValueError):
        return None
    current = time.time() if now is None else float(now)
    if blocked_until > current:
        return data
    return None


def _record_upload_risk_block(
    session_path,
    *,
    ret,
    punish_url,
    slot,
    cooldown_sec,
    record_id=None,
    now=None,
):
    """把上传命中的用户验证写入本地冷却状态，并完整保留处罚 URL。

    处罚 URL 中的 ``x5secdata`` 是平台签发的整段验证票据，只保存在本机
    runtime 文件里，便于人工在官方页面处理；不写入飞书或普通日志。
    文件按店铺 Session 的 hash 隔离，和 Session 一样不进版本库。
    """
    current = time.time() if now is None else float(now)
    blocked_until = current + max(0.0, float(cooldown_sec))
    path = _upload_risk_state_path(session_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "reason": "upload_user_validation",
        "recorded_at": current,
        "blocked_until": blocked_until,
        "slot": str(slot or ""),
        "record_id": str(record_id or ""),
        "ret": [str(item) for item in (ret or [])],
        "punish_url": str(punish_url or ""),
    }
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
    return path, blocked_until


def _format_risk_time(timestamp):
    """日志与报错里用本地时间展示冷却到期点。"""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(timestamp)))


def _normalize_age_measurement(schema, form):
    """将飞书年龄区间转换成天猫适用年龄控件的提交值。"""
    item_prop = form.get("itemProp") or {}
    raw = item_prop.get("p-20017")
    if isinstance(raw, str) and raw.lstrip().startswith("{"):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise AutoPublishError("适用年龄的区间 JSON 无效") from None
    if not isinstance(raw, dict) or not {"最小", "最大", "单位"}.intersection(raw):
        return

    def find_widget(node):
        if isinstance(node, dict):
            if node.get("name") == "p-20017" and node.get("uiType") == "taoSirProp":
                return node
            children = node.values()
        elif isinstance(node, list):
            children = node
        else:
            return None
        for child in children:
            widget = find_widget(child)
            if widget is not None:
                return widget
        return None

    widget = find_widget((schema.get("window_json") or {}).get("models")) or {}
    expression = widget.get("expression") or []
    low, high, unit = (str(raw.get(key, "")).strip() for key in ("最小", "最大", "单位"))
    if not (low.isascii() and low.isdigit() and high.isascii() and high.isdigit()
            and len(low) <= 10 and len(high) <= 10 and int(low) <= int(high)):
        raise AutoPublishError("适用年龄须填写有效的最小和最大整数，且最小值不能大于最大值")
    if not unit or not any(option.get("text") == unit and option.get("value") not in (None, -1, "-1")
                           for option in widget.get("units") or [] if isinstance(option, dict)):
        raise AutoPublishError("适用年龄的单位不在当前天猫类目的可选范围内")
    if [part.get("type") for part in expression] != ["input", "operator", "input"] or not expression[1].get("text"):
        raise AutoPublishError("当前天猫类目未提供适用年龄区间格式")
    # 发布页 7086.js 的 Measurement 控件拼接两个输入、分隔符和单位文案，
    # 因此提交「6-24个月」这样的字符串，单位来自当前类目的 units。
    item_prop["p-20017"] = f"{int(low)}{expression[1]['text']}{int(high)}{unit}"


def _log_publish_validation(logger, phase, response):
    """记录目标字段的校验响应，避开可能包含敏感信息的原始响应。"""
    errors = response.get("formError") or {}
    item_prop = errors.get("itemProp") or {}
    for field, detail in (
        ("p-20017", (item_prop.get("itemMessage") or {}).get("p-20017")),
        ("sku", errors.get("sku")),
    ):
        if isinstance(detail, dict):
            logger.warning("步骤:天猫接口校验 phase=%s field=%s message=%s",
                           phase, field,
                           json.dumps(detail.get("message"), ensure_ascii=False)[:1200])


def _run_publish(payload: dict[str, Any]) -> dict[str, Any]:
    """纯接口主链：映射 → Session → 类目 → schema → 传图 → 组表 → 草稿/正式。"""
    from tmall.browser import BrowserLoginError, ensure_login as do_ensure_login
    from tmall.browser.runtime import launch_tmall_page
    from tmall.client import TmallClient
    from tmall.publish import (
        PublishError,
        ai_category_submit,
        build_form_values,
        fetch_publish_schema,
        publish_formal,
        publish_to_warehouse_draft,
        resolve_leaf_cat_id,
    )
    from .feishu_map import map_prepare_to_publish
    from applications.tmall_publish.src.feishu_writeback import item_detail_url, write_publish_result
    from applications.tmall_publish.src.spec_db import DbError, write_one_published_to_db

    raw_shop = payload.get("shop_info")
    shop_info = raw_shop if isinstance(raw_shop, dict) else {}
    shop = _platform_shop_name(shop_info.get("name") or payload.get("shop"))
    # 缺省模式与 恩零 的天猫应用配置一致。显式指定草稿时仍保留草稿行为。
    # 先验证写入开关，避免上传、登录或回写之后才发现参数不合法。
    for key in ("do_submit", "write_db", "update_feishu", "ensure_login", "export_session",
                "use_probe_defaults", "ai_category_submit", "require_mobile_images", "preview_draft"):
        if key in payload:
            _flag(payload, key)
    submit_mode = str(payload.get("submit_mode", "formal")).strip()
    if payload.get("do_submit") is False and submit_mode == "formal":
        raise AutoPublishError("关闭提交时请明确使用 submit_mode=warehouse_draft 保存仓库草稿")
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
        _log_publish_sku_schema(logger, schema, cat_id)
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
            sleep_before_uploads,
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
        from tmall.publish.upload import UploadValidationError
        from taskhub_gateway.lease import ensure_lease
        # 冷却按店铺会话隔离。验证期间停止上传，不切换另一条通道重发。
        if _active_upload_risk_block(session_path):
            raise AutoPublishError("该店铺素材上传仍在冷却期，请先在官方页面完成验证")
        sleep_before_uploads(pace_cfg, log=logger)
        for index, (slot, path) in enumerate(uploads):
            ensure_lease()
            try:
                uploaded = _upload_publish_asset(client, path, referer=str(publish_url or ""), slot=slot)
            except UploadValidationError as exc:
                _record_upload_risk_block(session_path, ret=exc.ret, punish_url=exc.punish_url,
                                          slot=slot, cooldown_sec=pace_cfg.risk_cooldown_sec)
                raise AutoPublishError("素材上传需要人工验证，已暂停该店铺上传") from None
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
        _normalize_age_measurement(schema, form_values)
        # 计量控件区分结构化值和 JSON 字符串。只记录目标属性，避免打印完整上架表单。
        measure_value = (form_values.get("itemProp") or {}).get("p-20017")
        logger.info("步骤:天猫接口请求字段 field=p-20017 type=%s value=%s",
                    type(measure_value).__name__,
                    json.dumps(measure_value, ensure_ascii=False)[:600])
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
            _log_publish_validation(logger, "preview", sku_preview)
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
        from taskhub_gateway.lease import ensure_lease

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
            for phase in ("preview", "submit"):
                response = publish_result.get(phase)
                if isinstance(response, dict):
                    _log_publish_validation(logger, phase, response)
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
        # 复用抖店 spec_db（taskhub_db）；写库失败只记 warn，不改上架结论。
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
