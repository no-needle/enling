# -*- coding: utf-8 -*-
"""任务：抖店无影刀上架。

主入参：``task_params`` = 完整「当前商品」字典（与影刀全局变量同形）。
``cdp_url`` 可省略，走 ``taskhub_core.defaults.resolve_cdp_url`` 全局默认。

两层职责
--------
- **调度层**（``python -m scheduler``）：按本机 ``DEVICE_ID`` 拉任意 job，再
  ``run_job``；设备常驻循环在这里。
- **本任务**：默认 ``mode=once``（单条 ``task_params`` / ``record_id``）。

::

    run_job("doudian_publish", {
        "task_params": { ...当前商品... },
        "do_submit": true,
    })
"""

from __future__ import annotations

# typing：payload。
from typing import Any

from taskhub_core.defaults import resolve_cdp_url
from taskhub_core.runlog import ensure_run_log, get_logger
from taskhub_gateway.lease import ensure_lease

from domains.doudian_publishing import auto
from domains.doudian_publishing.auto import (
    AutoPublishError,
    record_id_of,
    defer_review,
)
from .workflow import (
    publish_from_task_params,
    publish_one_record,
)


JOB_NAME = "doudian_publish"


def _account_login_phone(account: dict[str, Any]) -> str:
    """短信登录手机号：phone > login_id > account_name。"""
    return str(
        account.get("phone")
        or account.get("login_id")
        or account.get("account_name")
        or ""
    ).strip()


def _task_login_phone(data: dict[str, Any], shop_info: dict[str, Any]) -> str | None:
    return _task_login_settings(data, shop_info)[0]


def _task_login_settings(data: dict[str, Any], shop_info: dict[str, Any]) -> tuple[str | None, str | None]:
    """按任务指定账号或实际 Worker 设备，选出本次短信登录手机号。"""
    requested = str(data.get("account_name") or data.get("子账号") or "").strip()
    accounts = [
        a for a in (shop_info.get("accounts") or []) if isinstance(a, dict)
    ]
    if not accounts:
        return requested or None, None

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
            raise AutoPublishError("任务指定的抖店账号未启用或未绑定本机")
        account = by_name[requested]
    elif len(eligible) != 1:
        raise AutoPublishError("无法确定本机可用的唯一抖店账号，请检查登录设备绑定或指定 account_name")
    else:
        account = eligible[0]
    # 手机号和来源必须取自同一个子账号，避免并发任务修改进程环境互相影响。
    flag = account.get("use_fnyunhao")
    provider = "fnyunhao" if flag is True else "mysql" if flag is False else None
    return _account_login_phone(account) or requested, provider


def run(payload: dict[str, Any]) -> dict[str, Any]:
    """统一任务入口。

    payload
    -------
    - ``task_params``：完整商品/任务参数（推荐；once 模式主路径）
    - ``task_param``：新队列业务对象，可包含完整商品参数或飞书商品引用
    - ``record_id``：兼容旧用法，从飞书拉单
    - ``channel_task``：从渠道队列导入的商品引用，执行时从飞书补齐参数
    - ``cdp_url``：可选；默认 ``CHROME_CDP`` / ``DOUDIAN_CHROME_CDP`` / ``127.0.0.1:9222``
    - ``do_submit``：仅 payload **顶层**可选；默认 True 正式提交。勿写进
      ``task_param``（误带会剔除）。队列下游创建时不会自动带上该字段。
    - ``force_republish``：顶层可选；允许已上架商品再走流程，不改变提交开关。
    - ``confirm_deleted_product_id``：在商家后台确认原商品已删除后，填写原 ID 字符串。
      只用于原设备的单次正式上架，仍会复核原店铺、审核记录及买家页。
    - ``ensure_login``：默认 True；上架前先开浏览器并等待登录
    - ``shop_info``：任务携带的店铺资料，用于确认上架目标
    - ``shop``：没有 ``shop_info.name`` 时使用的目标店铺
    - ``anti_risk``：防风控（间隔/阻塞/旁路）；也可用 ``当前应用的 .env`` 的 ``DOUDIAN_ANTI_RISK*``
    - ``freight_id`` / ``运费模版映射``：运费模板（也可用 ``DOUDIAN_FREIGHT_ID``）
    """
    # 同一进程可能执行多个任务，退出时恢复原上下文，避免 CLI 或旧网关误走下游。
    single_product = any(payload.get(key) for key in ("record_id", "task_param", "task_params", "channel_task"))
    token = defer_review.set(payload.get("_defer_doudian_review") is True and single_product)
    try:
        return _run_publish(payload)
    finally:
        defer_review.reset(token)


def _has_review_note(fields):
    # 老任务和新任务都可能只剩备注，跨设备复查时必须识别两种写法以免重发。
    remark = str(auto.get_text(fields.get("备注")) or "")
    return any(note in remark for note in (auto.REVIEW_NOTE, auto.PENDING_NOTE))


def _publish_single_product(product: dict[str, Any], *, confirmed_id: str | None, **options) -> dict[str, Any]:
    """人工确认只解除一张旧回执，普通重试继续走原有的防重复提交流程。"""
    record_id = record_id_of(product)
    shop = auto.resolve_shop_name(options["shop"], product, env_fallback=False)
    if confirmed_id is None:
        # 失败任务可能换机重跑。飞书审核期间只写状态和备注，另一台设备不能把空 ID 当成未提交。
        # 仅对有异常或审核标记、且本机没有回执的快照补查，避免每个新商品多请求一次飞书。
        if (options["do_submit"] and options["update_feishu"] and record_id and shop
                and not product.get("_force_republish") and not auto.get_text(product.get("商品ID"))
                and (auto.get_text(product.get("上架状态")) in ("数据异常", "审核中")
                     or _has_review_note(product))):
            loader = auto.DoudianFeishuLoader()
            options["loader"] = loader
            if not auto.pending_receipt_path(loader, record_id, shop).is_file():
                fields = loader.get_product_record(record_id).get("fields") or {}
                if (not auto.get_text(fields.get("商品ID")) and
                        (auto.get_text(fields.get("上架状态")) == "审核中" or
                         _has_review_note(fields))):
                    raise AutoPublishError("飞书显示商品已提交，本机没有核验回执，请回到原设备复查，勿重复发布")
        return publish_from_task_params(product, **options)

    if (not record_id or not shop or auto.get_text(product.get("商品ID"))
            or auto.get_text(product.get("上架状态")) == "已上架"):
        raise AutoPublishError("确认删除仅用于有飞书记录、店铺且商品 ID 为空的原任务")
    loader = auto.DoudianFeishuLoader()
    receipt = auto.pending_receipt_path(loader, record_id, shop)
    if not auto.receipt_matches(receipt, confirmed_id):
        raise AutoPublishError("确认的商品 ID 与本机待核验回执不符或回执已处理，请核对原任务和设备")

    # 买家页失效也可能是正常审核。人工确认仍须核对原店、指定 ID、最新飞书及平台响应。
    # 复用同一个自动化浏览器，商家查询报错或查到在审、在售商品时都不能解除防重。
    browser = auto.DoudianPublishBrowser()
    try:
        browser.open()
        auto.verify_publish_shop(browser, shop, login=options["ensure_login"], login_phone=options["login_phone"], sms_provider=options.get("sms_provider"))
        report = {"商品ID": confirmed_id, "block": []}
        progress = auto.review_once(browser.context, report, browser.page, {})
        if not progress or progress["missing"] != 1:
            state = report.get("商品核验") or "查询异常"
            raise AutoPublishError(f"原商品核验结果为{state}，未重新发布，请移除删除确认后复查原商品")
        fields = loader.get_product_record(record_id).get("fields") or {}
        if (auto.get_text(fields.get("商品ID")) or
                auto.get_text(fields.get("上架状态")) not in ("数据异常", "待上架", "审核驳回")):
            raise AutoPublishError("飞书已有商品或上架状态不允许重新发布，请核对原商品")
        ensure_lease()
        log = get_logger(JOB_NAME)
        if not auto.clear_pending_receipt(receipt, report, log):
            raise AutoPublishError("原商品回执已变化或无法清理，已停止重新发布")
        log.info("步骤:已人工确认原商品 %s 删除，按正常流程重新上架", confirmed_id)
        # 不设置强制发布。真正上架前仍按常规流程核对飞书和可能出现的新回执。
        return publish_from_task_params(product, browser=browser, loader=loader, **options)
    finally:
        browser.close()


def _hold_prohibited_shop(report, shop, log):
    """区分平台明确禁令与同为 10013 的普通属性校验，禁止重放创建请求。"""
    from ._browser_publish import _platform_prohibition

    blocks = report.get("block") or []
    if not any(str(b).startswith("addWithSchema") and "code=10013 " in str(b)
               and _platform_prohibition(str(b)) for b in blocks):
        return
    try:
        if not shop:
            raise ValueError("缺少店铺")
        client = auto._mode_client()
        if client:
            # 旧网关拒绝 browser=False 的自动请求，不能误切到网页或解除已有降级。
            result = client._call("POST", "/api/worker/doudian-publish-modes",
                                  body={"shop": shop, "browser": False, "pause": True})
            if len(result["items"]) != 1 or result["items"][0]["source"] != "platform_hold":
                raise ValueError("未确认暂停")
        else:
            marker = auto._browser_marker(shop).with_suffix(".hold")
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
        note = "平台禁止模拟发品，已暂停该店自动发布"
    except (auto.TaskHubError, OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        # 上报失败必须保留平台原始原因，也不能用本地标记冒充跨设备暂停成功。
        note = f"平台禁止模拟发品，未确认店铺暂停（{type(exc).__name__}），请人工核对网关"
    log.warning("步骤:%s 店铺=%s", note, shop)
    report["block"] = [note, *blocks]


def _run_publish(payload: dict[str, Any]) -> dict[str, Any]:
    ensure_run_log(JOB_NAME)
    log = get_logger(JOB_NAME)

    data = dict(payload or {})
    # JSON 字符串即使写成 false 也会被 Python 判真，所有写入开关先验证再使用。
    for key in ("do_submit", "write_db", "update_feishu", "force_republish", "use_spec_db",
                "enable_spec_code", "ensure_login"):
        if key in data and type(data[key]) is not bool:
            raise AutoPublishError(f"{key} 必须是布尔值 true 或 false")
    mode = data.get("mode", "once")
    if mode != "once":
        raise AutoPublishError("渠道队列已下线，请通过设备调度执行单次上架")
    enable_spec_code = bool(data.get("enable_spec_code", False))
    use_spec_db = bool(data.get("use_spec_db", False))
    update_feishu = bool(data.get("update_feishu", True))
    ensure_login = bool(data.get("ensure_login", True))
    cdp_url = resolve_cdp_url(data.get("cdp_url") or data.get("cdp"))
    asset_dir = data.get("asset_dir")
    business = data.get("task_param")
    if "task_param" in data and not isinstance(business, dict):
        raise AutoPublishError("task_param 必须是 JSON 对象")
    # 拷贝后再剔运行开关：do_submit / force_republish 只认 payload 顶层，
    # 不应混进商品字段（task_param / task_params）。误带入时直接丢弃。
    business = dict(business or {})
    business.pop("do_submit", None)
    business.pop("force_republish", None)
    # 缺省正式提交；仅顶层显式 false 才试跑。force_republish 只放行已上架，不改提交。
    do_submit = bool(data.get("do_submit", True))
    force_republish = data.get("force_republish") is True
    confirmed_id = data.get("confirm_deleted_product_id")
    if confirmed_id is not None:
        # 商品编号可能超出 JavaScript 安全整数范围，必须由操作者显式输入完整字符串。
        if (not isinstance(confirmed_id, str) or not confirmed_id.isascii() or
                not confirmed_id.isdigit() or not confirmed_id.strip("0")):
            raise AutoPublishError("confirm_deleted_product_id 必须填写已确认删除的原商品 ID 字符串")
        if not do_submit or not update_feishu or force_republish:
            raise AutoPublishError("确认删除只支持单次正式上架并回写飞书，不能与强制发布同时使用")
    shop_info = data.get("shop_info")
    shop_info = shop_info if isinstance(shop_info, dict) else {}
    task_shop = str(shop_info.get("name") or "").strip()
    task_channel = str(shop_info.get("channel") or data.get("channel") or "").strip()
    shop = task_shop or str(data.get("shop") or business.get("shop") or "").strip() or None
    anti_risk = data.get("anti_risk")
    # 任务级运费配置（与环境变量合并在 load_freight_config）
    freight_config: dict[str, Any] = {}
    if data.get("freight_id") not in (None, ""):
        freight_config["freight_id"] = data.get("freight_id")
    if isinstance(data.get("运费模版映射"), dict):
        freight_config["运费模版映射"] = data["运费模版映射"]
    elif isinstance(data.get("freight_name_map"), dict):
        freight_config["运费模版映射"] = data["freight_name_map"]

    task_params = data.get("task_params")
    if isinstance(task_params, dict):
        task_params = dict(task_params)
        task_params.pop("do_submit", None)
        task_params.pop("force_republish", None)
    record_id = str(data.get("record_id") or business.get("record_id") or "").strip()
    # 来源任务 ID 标识渠道副本。只有引用字段的业务对象也需要先从飞书加载完整商品。
    reference_keys = {"record_id", "link_no", "channel", "shop", "source_task_id"}
    queue_reference = (
        "channel_task" in data
        or bool(data.get("source_task_id") or data.get("legacy_source_id"))
        or bool(business and record_id and business.keys() <= reference_keys)
    )
    prepared = bool(data.get("prepared_upstream_task_id"))
    if prepared:
        # 上游已组装完整商品，新格式直接使用 task_param，旧格式可以回退。
        task_params = business or task_params
        if not isinstance(task_params, dict) or not task_params:
            raise AutoPublishError("已准备任务缺少可用的 task_param")
    if not prepared and (
        (queue_reference and ("channel_task" in data or not task_params))
        or ((force_republish or confirmed_id) and record_id and not task_params and not business.get("上架属性"))
    ):
        # 复用原渠道任务的参数构建逻辑。飞书读取发生在 Worker 执行时。
        from domains.product.load import build_task_params_from_queue_task

        legacy = data.get("channel_task")
        source = dict(legacy) if isinstance(legacy, dict) else {}
        for key in ("record_id", "link_no", "channel", "shop"):
            value = data.get(key) or business.get(key)
            if value:
                source[key] = value
        if shop:
            source["shop"] = shop
        if task_channel:
            source["channel"] = task_channel
        source["task_id"] = data.get("source_task_id") or data.get("legacy_source_id") or source.get("task_id")
        task_params = build_task_params_from_queue_task(source)
    elif not task_params and "task_param" in data:
        if not business and not record_id:
            raise AutoPublishError("task_param 缺少商品参数或飞书 record_id")
        task_params = business
    if mode == "once" and not (isinstance(task_params, dict) and task_params or record_id):
        raise AutoPublishError("单次上架缺少商品参数或 record_id")
    if confirmed_id and (not task_params or mode != "once" or
                         (record_id and record_id_of(task_params) not in ("", record_id))):
        raise AutoPublishError("确认删除需要单次上架任务且飞书记录必须一致")
    log.info(
        "步骤:解析入参 mode=%s do_submit=%s cdp=%s record_id=%s has_task_params=%s",
        mode,
        do_submit,
        cdp_url,
        record_id or "-",
        isinstance(task_params, dict) and bool(task_params),
    )

    # 使用账号名进入原短信登录流程，跳过登录时只执行现有店铺核对。
    login_phone, provider = _task_login_settings(data, shop_info) if ensure_login else (None, None)
    if isinstance(task_params, dict) and task_params:
        # 只有下面明确放行的任务级开关可以触发重发，飞书数据和嵌套参数不能绕过回执检查。
        task_params = dict(task_params)
        task_params.pop("_force_republish", None)
        task_params.pop("confirm_deleted_product_id", None)
        # 手工下发的完整商品可能只在任务顶层带飞书记录 ID。补进副本，确保校验失败也能回写原行。
        if record_id and not record_id_of(task_params):
            task_params = {**task_params, "记录id": record_id}
        if force_republish and task_params.get("上架状态") == "已上架":
            # 仅调整本次运行传给上架入口的副本，飞书原始状态由现有提交回写流程维护。
            log.info("步骤:重复上架测试，继续执行已上架商品 do_submit=%s", do_submit)
            task_params = {**task_params, "上架状态": "待上架", "_force_republish": True}
        if task_shop:
            # 店铺与渠道由任务携带的目录资料决定，同步给后续上架和回写步骤。
            # 飞书商品中的店铺字段可能是旧值，不能覆盖任务指定的上架目标。
            task_params = {**task_params, "shop": task_shop, "销售店铺": task_shop}
            if task_channel:
                task_params["销售渠道"] = task_channel
        link_no = task_params.get("链接编号") or ""
        log.info("步骤:task_params上架 链接编号=%s", link_no or "-")
        # 上架流程用任务解析出的目标店铺校验浏览器登录态。
        report = _publish_single_product(
            task_params,
            confirmed_id=confirmed_id,
            cdp_url=cdp_url,
            asset_dir=asset_dir,
            do_submit=do_submit,
            enable_spec_code=enable_spec_code,
            use_spec_db=use_spec_db,
            update_feishu=update_feishu,
            write_db=bool(data.get("write_db", True)),
            ensure_login=ensure_login,
            login_phone=login_phone,
            sms_provider=provider,
            shop=shop,
            anti_risk=anti_risk if isinstance(anti_risk, dict) else None,
            freight_config=freight_config or None,
        )
    elif record_id:
        log.info("步骤:record_id上架 record_id=%s", record_id)
        report = publish_one_record(
            record_id,
            cdp_url=cdp_url,
            asset_dir=asset_dir,
            do_submit=do_submit,
            enable_spec_code=enable_spec_code,
            use_spec_db=not data.get("skip_spec_db", False),
            ensure_login=ensure_login,
            login_phone=login_phone,
            sms_provider=provider,
            shop=shop,
        )
    else:
        raise AutoPublishError(
            "once 模式需要 payload.task_params（完整商品参数）"
            "或兼容字段 record_id"
        )
    if do_submit and report.get("block"):
        _hold_prohibited_shop(report, shop or auto.resolve_shop_name(task_params or {}, env_fallback=False), log)
    ok = not bool(report.get("block"))
    if ok and not do_submit and not report.get("skipped") and not report.get("商品ID"):
        # 试跑没有商品 ID，网关记为已跳过，避免和正式上架成功混在一起。
        report["dry_run"] = True
    # 单次任务已完成平台响应处理和结果回写，直接回报网关，避免空等占用设备。
    log.info(
        "步骤:once结束 ok=%s block=%s 商品ID=%s",
        ok,
        len(report.get("block") or []),
        report.get("商品ID") or "-",
    )
    pending = report.pop("pending_review", None)
    if pending:
        pending["shop"] = shop or pending["shop"]
    return {
        **({"pending_review": pending} if pending else {}),
        "job": JOB_NAME,
        "mode": "once",
        "ok": ok,
        "report": report,
        "cdp_url": cdp_url,
    }
