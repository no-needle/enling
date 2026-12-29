"""上架工作流的纯数据转换。节点只处理参数和回执，数据库事务与调度仍由网关管理。

查询计划来自已保存的任务。准备和审核回执不得替换渠道、店铺、设备或执行目标。
"""

from .publishing import PUBLISH_FLOWS


def _query_parameters(plan, scope, shop, app, result, item):
    """核对实际店铺和查询范围，只保留允许传给上架节点的业务选项。"""
    job = plan["job"]
    if (not shop or not shop["enabled"] or not app or not app["enabled"]
            or scope != {"channel": shop["channel"], "shop": shop["name"]}
            or result.get("product_scope") != scope):
        raise ValueError("商品查询未确认渠道和店铺，或店铺配置发生变化")
    rid = item.get("record_id") if isinstance(item, dict) else None
    if not isinstance(rid, str) or not rid.startswith("rec") or not rid.isascii() or not rid.isalnum():
        raise ValueError("飞书商品记录编号无效")
    # 仅保留业务默认值，清除上次商品身份、嵌套派发及重发选项。
    params = {k: v for k, v in app["default_payload"].items() if k in {
        "ensure_login", "anti_risk", "freight_id", "enable_spec_code", "use_spec_db",
        "update_feishu", "write_db", "asset_dir", "cdp_url", "freight_name_map"}}
    params.update(mode="once", record_id=rid, **scope)
    # 由平台声明实际提交开关。不同渠道在非正式模式下的草稿行为不同。
    params.update(PUBLISH_FLOWS[job]["formal" if plan["submit"] else "trial"])
    if not plan["submit"]:
        params.update(update_feishu=False, write_db=False)
    return params


def _map_product_result(is_preparation, job, config, target_payload, value, tid):
    """只修改本轮新建的下游参数副本。商品变更时中止派发，避免误上架。"""
    # 飞书准备 → 各平台上架：同步 record_id / 链接编号，去掉陈旧 task_params。
    if (
        is_preparation
        and job in PUBLISH_FLOWS
        and config["target_key"] == "task_param"
    ):
        if config.get("query_record") and (
            not isinstance(value, dict) or value.get("记录id") != config["query_record"]
        ):
            mapping_error = "准备结果与原查询记录编号不一致"
            raise ValueError(mapping_error)
        if config.get("query_record"):
            # 飞书记录在排队期间可能改店或已被处理，重新核对实际商品字段。
            shop_name, channel = target_payload["shop"], target_payload["channel"]
            if (value.get("销售渠道") != channel or value.get("上架状态") != "待上架"
                    or value.get("销售店铺") not in (shop_name, f"{shop_name}_{channel}")):
                mapping_error = "商品已变更店铺、渠道或上架状态"
                raise ValueError(mapping_error)
        target_payload["prepared_upstream_task_id"] = tid
        target_payload.pop("task_params", None)
        for key, field in (("record_id", "记录id"), ("link_no", "链接编号")):
            if isinstance(value, dict) and value.get(field):
                target_payload[key] = value[field]
                source = target_payload.get("channel_task")
                if isinstance(source, dict):
                    target_payload["channel_task"] = {
                        **source,
                        key: value[field],
                    }
    # 正式链路不继承试跑/重上架开关；历史模板常误带 do_submit:false。
    if PUBLISH_FLOWS.get(job, {}).get("legacy_formal"):
        if not config.get("query_record"):
            target_payload.pop("do_submit", None)
        target_payload.pop("force_republish", None)


def _review_task(rule, row, body, receipt, scheduled):
    """将实际提交回执映射到原 Worker 的定时审核任务，复用通用下游创建与幂等逻辑。"""
    # 商品 ID 可能超过 JavaScript 安全整数范围，在服务端始终用十进制字符串核对。
    product_id = str(receipt.get("product_id") or "").strip() if isinstance(receipt, dict) else ""
    if not product_id.isascii() or not product_id.isdigit() or not product_id.strip("0"):
        raise ValueError("抖店提交回执缺少有效商品 ID，无法生成审核任务，请核对原商品")
    payload = dict(body)
    # 保留店铺、登录和回写设置。回执已含实际商品时不再复制整份飞书参数，避免使用过期快照。
    for key in ("task_id", "upstream_task_id", "downstream_task_id", "prepared_upstream_task_id",
                "channel_task", "do_submit", "force_republish", "review_retry", "_downstream_config"):
        payload.pop(key, None)
    if receipt.get("product"):
        payload.pop("task_param", None)
        payload.pop("task_params", None)
    # 上架阶段已查过一次，后续重试从同一进度继续，保留首次确认审核中、首次查询异常等信息。
    if isinstance(receipt.get("progress"), dict):
        payload["review_retry"] = receipt["progress"]
    return {
        "result_key": "pending_review", "target_key": "pending_review",
        "task": {
            "job": rule["review"], "payload": payload, "env_packages": [rule["platform"]],
            "assign_device": True, "device_id": row["consumer"], "priority": row["priority"],
            "shop_key": row["shop_key"], "account_name": row["account_name"],
            # 平台已经收单，后续审核独立计时，不能沿用上架任务可能即将到期的截止时间。
            "schedule_type": "once_at", "schedule_expr": scheduled,
        },
    }


def _review_progress(body, retry):
    """仅允许从上次进度前进一步。异常轮次返回空值，交给网关终止本次调度。"""
    # 只接收审核进度，禁止回报改写设备、店铺或商品回执。轮次必须递增，避免异常 Worker 无限排队。
    previous = body.get("review_retry") or {}
    attempt = retry.get("attempt") if isinstance(retry, dict) else None
    prior = previous.get("attempt", 0) if isinstance(previous, dict) else None
    # 即使平台一直没有返回在审记录，也只校验轮次连续性，不设审核时长上限。
    if type(attempt) is int and type(prior) is int and attempt == prior + 1 and attempt >= 1:
        return {
            key: retry[key] for key in ("attempt", "seen_pending", "missing", "errors", "pending_written")
            if key in retry and isinstance(retry[key], int)
        }
    return None
