# -*- coding: utf-8 -*-
"""无影刀抖店上架流程（对照 process70 + process69 + process33）。

每次处理一个商品，先核对店铺和素材，再提交并保存送审回执。

once 模式仍可单独 ``open/close`` 一扇窗；也可注入已有 ``browser``。

说明：新版 Chrome 对默认 User Data 禁用 CDP 9222，上架不再 ``connect_over_cdp``。
"""

from __future__ import annotations
from taskhub_gateway.lease import LeaseLost  # 失去调度租约时立即中止提交。
from pathlib import Path  # 定位单次任务的素材目录。
from typing import Any  # 标注商品和回执中的动态业务字段。

from taskhub_core.defaults import resolve_cdp_url
from taskhub_core.runlog import get_logger
from domains.product.spec_db import (
    load_spec_code_map,
)
from .feishu_product import (
    DEFAULT_FOLDERS,
    list_images,
    load_freight_config,
    validate_main_image_aspects,
)
from doudian.publish.anti_risk import (
    AntiRiskConfig,
    load_anti_risk_config,
)
from doudian.publish.risk import (
    BrowserRiskError,
    DoudianBrowserRiskSession,
    make_execute_js,
)
from doudian.browser.login import (
    BrowserLoginError,
)
from .pipeline import (
    dump_report,
    publish_product,
)
from domains.product.assets import (
    AssetError,
    prepare_product_assets,
)
from domains.doudian_publishing import auto
from .policies import _spec_binding_error, _stock_delivery_days, _web_picture_rows


def publish_from_task_params(
    task_params: dict[str, Any],
    *,
    loader: auto.DoudianFeishuLoader | None = None,
    cdp_url: str | None = None,
    asset_dir: str | Path | None = None,
    do_submit: bool = True,
    enable_spec_code: bool = False,
    use_spec_db: bool = False,
    update_feishu: bool = True,
    write_db: bool = True,
    prefer_local_assets: bool = False,
    ensure_login: bool = True,
    login_phone: str | None = None,
    sms_provider: str | None = None,
    shop: str | None = None,
    browser: auto.DoudianPublishBrowser | None = None,
    close_browser: bool | None = None,
    anti_risk: AntiRiskConfig | dict[str, Any] | None = None,
    freight_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """用任务参数上架一单（对照 process47，用时补数）。

    ``browser`` 复用
    ---------------
    - 不传：本函数自行 ``open``，默认结束时 ``close``（once 模式）
    - 传入：复用已开首页；默认**不关**（由调用方统一关闭）

    成功后立刻 ``write_one_published_to_db``（可用 ``write_db=False`` 跳过）。
    队列 ``task_params`` **不必**预写本地路径 / 规格明细 / 上架属性。
    """
    log = get_logger("doudian.publish.auto")
    if not isinstance(task_params, dict) or not task_params:
        raise auto.AutoPublishError("task_params 必须是非空对象")

    risk_cfg = (
        anti_risk
        if isinstance(anti_risk, AntiRiskConfig)
        else load_anti_risk_config(
            anti_risk if isinstance(anti_risk, dict) else None
        )
    )
    product = dict(task_params)
    record_id = auto.record_id_of(product)
    # 上架必须以本单指定的店铺为准，缺字段时由校验步骤拦截。
    target_shop = auto.resolve_shop_name(shop, product.get("shop"), product, env_fallback=False)
    log.info(
        "步骤:开始上架 记录id=%s 链接编号=%s 上架状态=%s",
        record_id or "-",
        product.get("链接编号") or "-",
        product.get("上架状态") or "-",
    )

    status = str(product.get("上架状态") or "")
    if status == "已上架" and not product.get("_force_republish"):
        log.info("步骤:跳过 已上架")
        return {
            "ok": ["已上架，跳过"],
            "warn": [],
            "block": [],
            "skipped": True,
            "记录id": record_id,
            "published_specs": [],
        }
    # 飞书文本可能是纯字符串，也可能是带 text 的列表。商品 ID 始终按字符串处理，避免长整数精度丢失。
    existing_id = str(auto.get_text(product.get("商品ID")) or "").strip()
    receipt = None
    recovered_locally = False
    if do_submit and update_feishu and record_id:
        loader = loader or auto.DoudianFeishuLoader()
        receipt = auto.pending_receipt_path(loader, record_id, target_shop)
        # 调度重试可能沿用创建任务时的旧快照，先查跨设备可见的飞书回执，再查本机未传完的回执。
        if not existing_id and not product.get("_force_republish"):
            fields = loader.get_product_record(record_id).get("fields") or {}
            existing_id = str(auto.get_text(fields.get("商品ID")) or "").strip()
            if not existing_id and receipt.is_file():
                existing_id = receipt.read_text(encoding="ascii").strip()
                if existing_id == "browser-pending":
                    raise auto.AutoPublishError("网页提交结果未知，请在原设备核对后使用 publish-receipt 处理")
                if not existing_id.isdigit() or int(existing_id) <= 0:
                    raise auto.AutoPublishError("本机商品回执无效，请先核对原商品，勿重复发布")
                recovered_locally = True
            if not existing_id and (auto.remote_pending(fields) or auto.get_text(fields.get("上架状态")) == "已上架"):
                raise auto.AutoPublishError("飞书已有待核验记录，请回到原设备复查，勿重复发布")
        elif product.get("_force_republish"):
            # 强制重发也不能覆盖结果未知的网页提交。
            if receipt.is_file() and auto.receipt_matches(receipt, "browser-pending"):
                raise auto.AutoPublishError("网页提交结果未知，请在原设备核对")
            if auto.WEB_PENDING in str(auto.get_text(loader.get_product_record(record_id)["fields"].get("备注")) or ""):
                raise auto.AutoPublishError("网页提交结果未知，请在原设备核对")
    reconcile = existing_id.isdigit() and int(existing_id) > 0 and not product.get("_force_republish")

    cdp = resolve_cdp_url(cdp_url, auto.env_value("DOUDIAN_CHROME_CDP"))
    _ = cdp  # 兼容旧入参；主路径已改走日常 Chrome profile

    own_browser = browser is None
    publish_browser = browser
    if close_browser is None:
        close_browser = own_browser

    asset_root: Path | None = None
    report: dict[str, Any] = {"ok": [], "warn": [], "block": []}

    try:
        if publish_browser is None:
            try:
                publish_browser = auto.DoudianPublishBrowser()
                publish_browser.open()
            except BrowserLoginError as exc:
                raise auto.AutoPublishError(str(exc)) from exc

        assert publish_browser is not None

        try:
            auto.verify_publish_shop(publish_browser, target_shop, login=ensure_login, login_phone=login_phone, sms_provider=sms_provider)
        except BrowserLoginError as exc:
            raise auto.AutoPublishError(str(exc)) from exc

        if reconcile:
            report["reconciled"] = True
            auto.attach_product_identity(report, existing_id)
            if recovered_locally and not auto.save_pending_product(loader, record_id, receipt, report):
                return report
            auto.verify_product_page(publish_browser.context, report, publish_browser.page)
            return auto.finish_publish(report, product, loader, record_id, do_submit, update_feishu, write_db, log)

        need_specs = not (
            isinstance(product.get("规格模板_list"), dict)
            and product.get("规格模板_list")
        )
        need_attrs = not (
            isinstance(product.get("上架属性"), dict) and product.get("上架属性")
        )
        if need_specs or need_attrs:
            log.info(
                "步骤:补齐飞书字段 need_attrs=%s need_specs=%s",
                need_attrs,
                need_specs,
            )
            try:
                feishu = loader or auto.DoudianFeishuLoader()
            except auto.FeishuLoadError as exc:
                raise auto.AutoPublishError(str(exc)) from exc
            cmap: dict[str, list[Any]] = {}
            if use_spec_db and enable_spec_code:
                try:
                    cmap = load_spec_code_map()
                except Exception as exc:  # noqa: BLE001
                    raise auto.AutoPublishError(f"读规格编号库失败: {exc}") from exc
            try:
                if need_attrs:
                    product = feishu.ensure_product_attrs(product)
                if need_specs:
                    product = feishu.ensure_product_specs(
                        product,
                        spec_code_map=cmap,
                        enable_code=enable_spec_code,
                    )
                loader = feishu
            except auto.FeishuLoadError as exc:
                raise auto.AutoPublishError(str(exc)) from exc

        log.info("步骤:准备素材 prefer_local=%s", prefer_local_assets)
        try:
            asset_root = prepare_product_assets(
                product,
                work_dir=asset_dir,
                prefer_local=prefer_local_assets,
            )
        except AssetError as exc:
            raise auto.AutoPublishError(str(exc)) from exc
        log.info("步骤:素材就绪 root=%s", asset_root)

        # 先返回标准阻断报告，让 Worker 按失败上报，飞书沿用已有租约校验和重试机制。
        # 下载完成后先检查整个白底图目录，让两个发布渠道在上传前共用同一条报错和飞书回写路径。
        white_dir = asset_root / (product.get("folders") or {}).get("white", DEFAULT_FOLDERS["white"])
        errors = validate_main_image_aspects(pc_paths=[], phone_paths=[], white_paths=list_images(white_dir))
        # 两个渠道都无法接受的错误先在本地报告。只有首维图片能消除错误时才需要查询渠道。
        binding_error = "；".join(errors) or _spec_binding_error(product, asset_root)
        shared_only = bool(do_submit and not errors and binding_error and
                           not _spec_binding_error(product, asset_root, browser=True))
        mode = auto.browser_mode(target_shop) if do_submit and (not binding_error or shared_only) else None
        browser_submit = mode is True
        if browser_submit and shared_only:
            binding_error = ""
            # 只在网页模式传入共享图片路径，保留原始飞书模板供多维组合校验。
            rows, first = _web_picture_rows(product, asset_root)
            if first:
                product = {**product, "skus": rows}
        if binding_error:
            log.error("步骤:%s", binding_error)
            report["block"].append(binding_error)
            report.update({"记录id": record_id, "asset_root": str(asset_root), "published_specs": []})
            return auto.writeback_feishu(
                report, loader=loader, record_id=record_id, do_submit=do_submit,
                update_feishu=update_feishu, log=log,
            )

        # 下载和解压期间用户可能手动切店。正式上架在采集签名和 Cookie 前只核对，不切换账号。
        if do_submit:
            auto.verify_publish_shop(publish_browser, target_shop, login=False)
        if browser_submit and (receipt is None or existing_id or receipt.exists()):
            raise auto.AutoPublishError("本店已降级，网页提交需要飞书记录、开启回写且没有待核验商品")
        log.info("步骤:创建页采签，提交渠道=%s", "网页" if browser_submit else "API")
        risk = DoudianBrowserRiskSession.from_page(
            publish_browser.page,
            browser=publish_browser.context,
        )
        with risk:
            try:
                risk.sync_session_cookies()
                signs = risk.harvest_risk_params()
                log.info(
                    "步骤:采签完成 has_msToken=%s has_a_bogus=%s",
                    bool(signs.get("msToken")),
                    bool(signs.get("a_bogus")),
                )
            except BrowserRiskError as exc:
                raise auto.AutoPublishError(str(exc)) from exc

            freight_cfg = load_freight_config(freight_config)
            log.info(
                "步骤:publish_product do_submit=%s freight_id=%s map_n=%s",
                do_submit,
                freight_cfg.get("freight_id") or "-",
                len(freight_cfg.get("运费模版映射") or {}),
            )
            # 在任务编排层显式传入天数，避免平台表单的默认值覆盖业务约定。
            delivery_days = _stock_delivery_days(product)
            log.info("步骤:现货发货时效 delivery_delay_day=%s", delivery_days)
            report = publish_product(
                {**product, "delivery_delay_day": delivery_days},
                asset_dir=asset_root,
                ms_token=signs.get("msToken"),
                a_bogus=signs.get("a_bogus"),
                execute_js=make_execute_js(risk),
                do_submit=do_submit,
                # 对齐影刀网页流程：有匹配图才为对应 SKU 写入图片。
                include_sku_pic=True,
                report_dir=asset_root.parent,
                anti_risk=risk_cfg,
                config=freight_cfg,
                browser_submit=browser_submit,
            )
        # 仅流水线确认通道明确拒绝时才会交出表单。验证码、禁止发布或响应不明都不会重提。
        form = report.pop("_web_form", None)
        if (form and do_submit and mode is not None and (browser_submit or report.get("risk_blocked"))
                and not report.get("商品ID") and not report.get("product_id") and not report.get("add_resp")):
            from ._browser_publish import _publish_page

            if not browser_submit and report.get("risk_blocked"):
                auto.set_browser_mode(target_shop, True, automatic=True)
                log.warning("步骤:该店已降级，后续商品使用网页提交")
            if receipt is None or existing_id or receipt.exists():
                report["block"].append("网页提交需要飞书记录、开启回写且没有待核验商品")
                return report
            report["publish_mode"] = "browser"
            # 报告仅保存控件名称及核对结论，不复制商品参数和页面内容。
            form["audit"] = report["web_validation"] = {}
            form["reserve"] = lambda: auto.reserve_browser(loader, record_id, receipt)
            try:
                auto.verify_publish_shop(publish_browser, target_shop, login=False)
                pid = _publish_page(publish_browser.page, target_shop, receipt, form)
            except LeaseLost:
                raise
            except Exception as exc:
                detail = str(exc) if type(exc) is ValueError else type(exc).__name__
                report["block"].append(f"网页发布未完成（{detail}）")
                report["hint"] = "请核对店铺商品和页面提示，勿重复发布"
                if receipt.exists() or form.get("reserving"):
                    # 占位冲突或点击结果不明时，不能用普通失败备注覆盖其他设备的待核验标记。
                    dump_report(report, asset_root.parent)
                    return report
            else:
                auto.attach_product_identity(report, pid)
                report["block"].clear()
                for key in ("risk_blocked", "risk_reason", "hint"):
                    report.pop(key, None)
                report["ok"].append(f"官方网页已提交商品 {pid}")
        if do_submit and report.get("商品ID") and not report.get("block"):
            # 核验可能等待几十分钟，其他 Worker 必须能在此之前读到同一个商品 ID。
            if receipt is not None and not auto.save_pending_product(loader, record_id, receipt, report):
                return report
            auto.verify_product_page(publish_browser.context, report, publish_browser.page)
    finally:
        if close_browser and publish_browser is not None:
            publish_browser.close()

    report["asset_root"] = str(asset_root) if asset_root else ""
    result = auto.finish_publish(report, product, loader, record_id, do_submit, update_feishu, write_db, log)
    if result.get("publish_mode") == "browser" and asset_root:
        # 写最终核验状态，不把调度交接参数和本机占位对象写进报告。
        summary = {k: result[k] for k in ("ok", "block", "warn", "商品ID", "商品核验", "publish_mode",
                                         "hint", "记录id", "商品链接", "web_validation") if k in result}
        try:
            result["report_path"] = str(dump_report(summary, asset_root.parent))
        except OSError:
            # 报告文件故障不能把已核验、已回写的成功订单变成可重试的失败任务。
            result.setdefault("warn", []).append("网页提交报告未能保存，请检查素材目录权限")
    return result


def publish_one_record(
    record_id: str,
    *,
    loader: auto.DoudianFeishuLoader | None = None,
    cdp_url: str | None = None,
    asset_dir: str | Path | None = None,
    do_submit: bool = True,
    enable_spec_code: bool = False,
    use_spec_db: bool = True,
    ensure_login: bool = True,
    login_phone: str | None = None,
    sms_provider: str | None = None,
    shop: str | None = None,
    freight_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """兼容：按飞书 record_id 拉「当前商品」再上架。"""
    feishu = loader or auto.DoudianFeishuLoader()
    spec_code_map: dict[str, list[Any]] = {}
    if use_spec_db:
        try:
            spec_code_map = load_spec_code_map()
        except Exception as exc:  # noqa: BLE001
            spec_code_map = {}
            _ = exc

    try:
        product = feishu.load_product_for_publish(
            record_id,
            spec_code_map=spec_code_map,
            enable_code=enable_spec_code,
        )
    except auto.FeishuLoadError as exc:
        raise auto.AutoPublishError(str(exc)) from exc

    return publish_from_task_params(
        product,
        loader=feishu,
        cdp_url=cdp_url,
        asset_dir=asset_dir,
        do_submit=do_submit,
        enable_spec_code=False,
        use_spec_db=False,
        update_feishu=True,
        ensure_login=ensure_login,
        login_phone=login_phone,
        sms_provider=sms_provider,
        shop=shop,
        freight_config=freight_config,
    )
