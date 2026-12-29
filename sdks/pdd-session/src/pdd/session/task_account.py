"""采集和上架共用设备账号筛选与会话映射，避免采集任务反向加载上架应用。"""

from .prepare import _resolve_account_alias
from ..errors import PublishError


def _session_alias_exists(alias: str) -> bool:
    """本机是否已有该 Session 别名（文件或 accounts 登记）。"""
    text = str(alias or "").strip()
    if not text:
        return False
    try:
        from pdd.session.store import AccountStore

        return AccountStore().exists(text)
    except Exception:  # noqa: BLE001 — 探测失败当作不存在，继续走店铺名兜底
        return False


def _task_session_account(data, shop_info, *, resolve=_resolve_account_alias, exists=_session_alias_exists):
    """将任务账号映射到本机 Session 别名，保留手工指定别名的优先级。

    恩零 店铺账号常是 ``店铺:角色``，拼多多 Session 按店铺登记；
    子账号名解析不到文件时，再用 ``shop_info.name`` / ``shop_key`` / 顶层 ``shop`` 反查。
    即使本机还没有 Session 文件，也返回归一化后的店铺干名（``pdd_哇爱旗舰店``），
    供后续 auto_login 写到正确路径——绝不能带着冒号角色去拼文件名。
    """
    explicit = str(data.get("account") or data.get("session_account") or "").strip()
    requested = str(data.get("account_name") or data.get("子账号") or "").strip()
    catalog_accounts = shop_info.get("accounts") or []
    device = data.get("_worker_device_id")
    eligible = [
        item for item in catalog_accounts
        if isinstance(item, dict) and item.get("enabled") and item.get("account_name")
        and (not item.get("login_device_ids") or device in item["login_device_ids"])
    ]
    if requested and catalog_accounts and not any(item["account_name"] == requested for item in eligible):
        raise PublishError("任务指定的拼多多账号未启用或未绑定本机")
    account = explicit or requested or (eligible[0]["account_name"] if len(eligible) == 1 else "")
    if not account and any(data.get(key) for key in ("channel_task", "legacy_source_id", "source_task_id")):
        raise PublishError("渠道任务未收到本机可用的唯一拼多多登录账号，请核对店铺关联和设备绑定后重新复制")
    resolved = resolve(account) if account else None
    if resolved and exists(resolved):
        return resolved
    # 子账号 / 未登记别名：回退到店铺展示名 / shop_key（剥渠道后缀后反查 Session）。
    shop_candidates = [
        shop_info.get("shop_key"),
        shop_info.get("name"),
        data.get("shop"),
        (data.get("task_param") or {}).get("销售店铺") if isinstance(data.get("task_param"), dict) else None,
        (data.get("task_param") or {}).get("shop") if isinstance(data.get("task_param"), dict) else None,
    ]
    for shop in shop_candidates:
        shop_text = str(shop or "").strip()
        if not shop_text:
            continue
        shop_alias = resolve(shop_text)
        if shop_alias and exists(shop_alias):
            return shop_alias
        # 磁盘还没有文件时，也接受店铺干名别名（交给 auto_login 落盘）。
        if shop_alias and not resolved:
            resolved = shop_alias
    if not resolved and any(data.get(key) for key in ("channel_task", "legacy_source_id", "source_task_id")):
        raise PublishError("渠道任务未收到本机可用的唯一拼多多登录账号，请核对店铺关联和设备绑定后重新复制")
    return resolved or None


def _login_credentials_from_shop(data, shop_info):
    """从 恩零 ``shop_info.accounts`` 取出本机要用的登录账号/密码/手机号。

    Session 文件按店铺登记；登录表单填的是 ``login_id``（手机号），不是
    ``哇爱旗舰店:数据员`` 这种展示名。payload 已带齐凭据时优先用，避免
    Worker 只依赖环境变量 ``PDD_LOGIN_*``（多店同机会串号）。
    """
    catalog = shop_info.get("accounts") if isinstance(shop_info, dict) else None
    catalog = catalog if isinstance(catalog, list) else []
    device = data.get("_worker_device_id")
    wanted = str(
        data.get("account_name") or data.get("account") or data.get("子账号") or ""
    ).strip()
    eligible = []
    for item in catalog:
        if not isinstance(item, dict) or not item.get("enabled"):
            continue
        devices = item.get("login_device_ids") or []
        if devices and device and device not in devices:
            continue
        eligible.append(item)
    chosen = None
    if wanted:
        for item in eligible:
            name = str(item.get("account_name") or "").strip()
            if name == wanted:
                chosen = item
                break
    if chosen is None and len(eligible) == 1:
        chosen = eligible[0]
    if not isinstance(chosen, dict):
        return None, None, None
    # 登录账号的取值（2026-12-09 杰哥定：**用账号名登录**）。
    #
    # 恩零 的 ``accounts[]`` 里三套东西：
    #   ``account_name`` —— 账号名，子账号写成 ``哇爱旗舰店:数据员``
    #   ``login_id``     —— 登录 ID，登记成手机号
    #   ``phone``        —— 收短信的手机号
    #
    # **登录框填 ``account_name``**，不是手机号。拼多多子账号要用
    # ``店铺名:子账号名`` 这种账号名登录；填手机号只在主账号场景成立。
    #
    # 判定带冒号（半角/全角）才用账号名：主账号的 ``account_name`` 常常只是
    # 店铺名，而店铺名不是可登录的账号，那种情况仍回落到 ``login_id``。
    account_name = str(chosen.get("account_name") or "").strip()
    is_sub_account = bool(account_name) and (":" in account_name or "：" in account_name)
    if is_sub_account:
        login_id = account_name
    else:
        login_id = str(chosen.get("login_id") or chosen.get("phone") or "").strip() or None
    password = str(chosen.get("password") or "").strip() or None
    # 手机号始终取 ``phone``/``login_id``：短信二次验证要用它，与登录账号无关。
    phone = str(chosen.get("phone") or chosen.get("login_id") or "").strip() or None
    return login_id, password, phone
