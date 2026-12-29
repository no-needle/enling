"""天猫上架模块。解析店铺、商品来源和类目，拒绝不完整的上游数据。"""

from __future__ import annotations

from typing import Any  # 标注来自平台的动态字段。
from .base import (
    AutoPublishError,
)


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
    """缺省才用默认值，拒绝会被隐式判真的字符串，避免误写入。"""
    value = payload.get(key, default)
    if type(value) is not bool:
        raise AutoPublishError(f"{key} 必须是布尔值 true 或 false")
    return value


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
    # 本地旧任务只带记录编号，不经过调度准备节点。直接复用商品读取，禁止跨应用调用。
    from domains.product.prepare import MissingProduct, describe_prepare_error, load_product

    try:
        task = load_product({"record_id": record_id})
    except MissingProduct as exc:
        if exc.args[0]:
            raise AutoPublishError("飞书 prepare 未返回 task_param") from exc
        raise AutoPublishError("飞书 prepare 失败：飞书主表记录不存在（1254043），历史表未能确认已上架，请核对链接编号和记录 ID") from exc
    except Exception as exc:
        _, message = describe_prepare_error(exc)
        raise AutoPublishError(f"飞书 prepare 失败：{message}") from exc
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
