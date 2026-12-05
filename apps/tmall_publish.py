"""天猫上架一期任务。按 Worker 的设备绑定选账号，只执行工作台登录。"""

# 复用业务配置加载和任务注册入口。
from common.envload import load_envs
from .registry import register

JOB_NAME = "tmall_publish"


class AutoPublishError(RuntimeError):
    """天猫任务参数有误。"""


def _task_login_phone(data, shop_info):
    requested = str(data.get("account_name") or data.get("子账号") or "").strip()
    accounts = shop_info.get("accounts") or []
    if not accounts:
        return requested or None
    device = data.get("_worker_device_id")
    # 设备由 Worker 领取后填入，未绑定设备的账号允许任意 Worker 使用。
    eligible = {
        str(account.get("account_name") or "").strip()
        for account in accounts
        if isinstance(account, dict) and account.get("enabled")
        and (not account.get("login_device_ids") or device in account["login_device_ids"])
    } - {""}
    if requested:
        if requested not in eligible:
            raise AutoPublishError("任务指定的天猫账号未启用或未绑定本机")
        return requested
    if len(eligible) != 1:
        raise AutoPublishError("无法确定本机可用的唯一天猫账号")
    return next(iter(eligible))


def run(payload):
    """按任务账号登录，返回工作台登录摘要。"""
    load_envs("tmall")
    # 与抖店一致：坏消息里 shop_info 可能不是对象，不能直接 .get。
    raw_shop = payload.get("shop_info")
    shop_info = raw_shop if isinstance(raw_shop, dict) else {}
    shop = shop_info.get("name") or payload.get("shop") or ""
    if payload.get("ensure_login") is False:
        return {"ok": True, "login": {"skipped": True}, "shop": shop}
    phone = _task_login_phone(payload, shop_info)
    if not phone:
        raise AutoPublishError("天猫任务缺少登录手机号")

    # 延迟导入浏览器依赖，允许没有安装 Playwright 的进程加载应用注册表。
    from tmall.browser import ensure_login
    from tmall.browser.runtime import launch_tmall_page

    with launch_tmall_page(cdp_url=payload.get("cdp_url")) as page:
        login = ensure_login(page, phone=phone)
    return {"ok": True, "login": login, "shop": shop}


register(JOB_NAME, run, replace=True)
