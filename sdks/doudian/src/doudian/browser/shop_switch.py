# -*- coding: utf-8 -*-
"""抖店按店铺名切换账户（对照影刀 process44 / process35 / process36）。

两条路径（场景不同）
--------
1. **填验证码后、进账户主页前**（process36）  
   短信登录填码 → 点「登录」→「请选择店铺」列表点目标店。  
   由 ``phone_login.ensure_phone_sms_login(shop=...)`` 调用。

2. **已是登录态、但当前店不是任务目标店**（process44「抖音登录_登录指定店铺」）  
   典型：打开 ``.chrome_automation_profile`` 时 Cookie 有效，已进商家主页，
   顶栏却是别的店 → 按任务参数 ``shop`` 顶栏切店：
   读顶栏店名 → 已匹配则跳过 → 否则点当前店入口 →「切换店铺」→
   列表点选（process35/36）。由 ``ensure_target_shop`` 调用。

入参：任务 ``shop`` / 商品 ``销售店铺``（如 ``哇爱昶安母婴专卖店``）。  
名称匹配：双向子串（比影刀 ``店铺名 not in 目标`` 略宽松）。

选择器对齐影刀 selectorsV2 稳定片段（``roleList`` / ``roleItem`` /
``introName`` / ``#ecom-login-account-modal``），不硬编码某一家店名。

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读切店超时。
import os

# re：从飞书关联字段抽店铺名；匹配「重试」按钮。
import re

# time：短等。
import time

# typing：page / 摘要。
from typing import Any

from taskhub_core.runlog import get_logger

from .login import BrowserLoginError

# 公共 RPA 操作统一在界面动作成功后等待，避免各流程重复计时。
from taskhub_browser.rpa import rpa_action

__all__ = [
    "resolve_shop_name",
    "shop_name_matches",
    "read_current_shop_name",
    "account_shop_modal_visible",
    "select_account_shop",
    "ensure_target_shop",
]

# 账户/角色列表容器与条目（process35「显示元素框」/ process36「显示元素框_新」）
_SEL_ROLE_LIST = (
    "[class*='roleList'], [class*='rolelist'], "
    "[class*='RoleList'], #ecom-login-account-modal [class*='role']"
)
_SEL_ROLE_ITEM = (
    "[class*='roleItem'], [class*='roleitem'], [class*='RoleItem'], "
    "[class*='index_roleItem']"
)
# 店名文案节点（影刀 introName / introname）
_SEL_INTRO_NAME = (
    "[class*='introName'], [class*='introname'], "
    "[class*='intro'][class*='Name'], [data-bytereplay-mask='true']"
)
_SEL_LOGINING = (
    "#ecom-login-account-modal .auxo-spin-text, "
    "#ecom-login-account-modal >> text=登录中, "
    ".auxo-spin-show-text >> text=登录中, "
    "text=登录中"
)
def resolve_shop_name(*sources: Any, env_fallback: bool = True) -> str:
    """从任务 / 商品字段解析目标店铺名。

    优先级：非空字符串参数 → 映射里的 ``shop`` / ``销售店铺`` →
    环境变量 ``DOUDIAN_PUBLISH_SHOP``。
    """
    for raw in sources:
        name = _coerce_shop_text(raw)
        if name:
            return name
    if env_fallback:
        return (os.getenv("DOUDIAN_PUBLISH_SHOP") or "").strip()
    return ""


def _coerce_shop_text(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, dict):
        for key in ("shop", "销售店铺", "店铺名称", "店铺"):
            if key in raw:
                got = _coerce_shop_text(raw.get(key))
                if got:
                    return got
        # 飞书单向关联常见形态
        if "text" in raw:
            return str(raw.get("text") or "").strip()
        if "text_arr" in raw and isinstance(raw["text_arr"], list) and raw["text_arr"]:
            return str(raw["text_arr"][0] or "").strip()
        return ""
    if isinstance(raw, (list, tuple)) and raw:
        return _coerce_shop_text(raw[0])
    return str(raw).strip()


def shop_name_matches(current: str, target: str) -> bool:
    """当前店名是否已覆盖目标（双向子串，忽略首尾空白）。"""
    a = (current or "").strip()
    b = (target or "").strip()
    if not a or not b:
        return False
    return b in a or a in b


def _timeout_ms() -> int:
    raw = (os.getenv("DOUDIAN_SHOP_SWITCH_TIMEOUT_SEC") or "30").strip()
    try:
        return int(max(5.0, float(raw)) * 1000)
    except ValueError:
        return 30_000


def read_current_shop_name(page: Any) -> str:
    """读取顶栏/头图当前登录店铺文案。"""
    # 发布页的 headerShopName 同时包含店铺类型和营业状态。先读可见的店名子节点，
    # 避免删除真实店名中的“旗舰店”后缀。多个节点同时可见时不能任选一个来确认身份。
    # 一次读取所有可见文本，避免先计数再取值时前端重新渲染导致节点消失。
    names = page.locator("[class*='shopTitle'] [class*='userName']:visible").all_inner_texts()
    if names:
        return names[0].strip() if len(names) == 1 else ""
    # 旧版后台没有独立的店名节点，保留原有顶栏选择器。
    locators = [
        ".headerShopName",
        "[class*='headerShopName']",
        "[class*='HeaderShopName']",
        "#compass-shop-header",
        "[class*='shopheaderwrapper']",
        "[class*='usercenter']",
    ]
    for sel in locators:
        try:
            loc = page.locator(sel).first
            if loc.count() == 0:
                continue
            text = (loc.inner_text(timeout=2000) or "").strip()
            text = re.sub(r"\s+", " ", text)
            if text:
                return text
        except Exception:  # noqa: BLE001
            continue
    return ""


def account_shop_modal_visible(page: Any, *, timeout_ms: int = 2500) -> bool:
    """填码点登录后、「请选择店铺 / 账户列表」弹窗是否可见（进主页前）。"""
    for sel in (
        "#ecom-login-account-modal",
        ".auxo-modal-wrap [class*='roleList']",
        ".auxo-modal-wrap [class*='rolelist']",
        "text=请选择店铺",
    ):
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=timeout_ms):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _click_first_visible(page: Any, selectors: list[str], *, timeout_ms: int) -> bool:
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.count() == 0:
                continue
            if not loc.is_visible(timeout=min(1500, timeout_ms)):
                continue
            rpa_action(loc.click, timeout=min(timeout_ms, 8000))
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _dismiss_retry_if_any(page: Any) -> None:
    """选店弹窗偶发「重试」（影刀 process36 开头等 3s）。"""
    try:
        # 优先弹窗内按钮，避免点到别处「重试」
        scoped = page.locator(
            "#ecom-login-account-modal >> text=重试, "
            ".auxo-modal-wrap >> text=重试"
        )
        if scoped.count() and scoped.first.is_visible(timeout=2000):
            rpa_action(scoped.first.click, timeout=3000)
            time.sleep(0.8)
            return
        btn = page.get_by_role("button", name=re.compile(r"重试"))
        if btn.count() and btn.first.is_visible(timeout=1500):
            rpa_action(btn.first.click, timeout=3000)
            time.sleep(0.8)
    except Exception:  # noqa: BLE001
        pass


def _role_list_container(page: Any) -> Any | None:
    """取可见的 roleList 容器（对照「显示元素框_新」）。"""
    loc = page.locator(_SEL_ROLE_LIST)
    try:
        n = loc.count()
    except Exception:  # noqa: BLE001
        return None
    for i in range(n):
        item = loc.nth(i)
        try:
            if item.is_visible(timeout=800):
                return item
        except Exception:  # noqa: BLE001
            continue
    return None


def _scroll_item_if_near_bottom(page: Any, item: Any, container: Any | None) -> None:
    """对齐 process36：条目中心靠近容器底边 100px 内则滚入视野。"""
    try:
        item_box = item.bounding_box()
        if not item_box:
            item.scroll_into_view_if_needed(timeout=5000)
            return
        center_y = item_box["y"] + item_box["height"] / 2.0
        cont_box = container.bounding_box() if container is not None else None
        if cont_box is None:
            item.scroll_into_view_if_needed(timeout=5000)
            return
        bottom = cont_box["y"] + cont_box["height"]
        if center_y >= bottom - 100:
            item.scroll_into_view_if_needed(timeout=5000)
            time.sleep(0.3)
    except Exception:  # noqa: BLE001
        try:
            item.scroll_into_view_if_needed(timeout=5000)
        except Exception:  # noqa: BLE001
            pass


def _wait_logining_gone(page: Any, *, timeout_ms: int = 15_000) -> None:
    """等「登录中」遮罩消失（影刀 wait disappear 登录中）。"""
    try:
        loc = page.locator(_SEL_LOGINING).first
        # 若从未出现，wait hidden 也可能立刻成功
        loc.wait_for(state="hidden", timeout=timeout_ms)
    except Exception:  # noqa: BLE001
        time.sleep(2.0)


def _item_shop_text(item: Any) -> str:
    """优先读 introName，否则整块 inner_text。"""
    try:
        name_loc = item.locator(_SEL_INTRO_NAME).first
        if name_loc.count():
            t = (name_loc.inner_text(timeout=1200) or "").strip()
            if t:
                return re.sub(r"\s+", " ", t)
    except Exception:  # noqa: BLE001
        pass
    try:
        return re.sub(r"\s+", " ", (item.inner_text(timeout=1500) or "").strip())
    except Exception:  # noqa: BLE001
        return ""


def select_account_shop(page: Any, shop: str, *, timeout_ms: int | None = None) -> dict[str, Any]:
    """在「请选择店铺」账户列表中点选（对照影刀 process36）。

    调用时机：短信验证码已填、已点「登录」，**尚未进入商家主页**。
    若弹窗未出现，返回 ``skipped=True``（可能单店账号直进主页，交给顶栏切店）。
    弹窗在但找不到店名 → 抛 ``BrowserLoginError``。
    """
    log = get_logger("doudian.browser.shop_switch")
    target = (shop or "").strip()
    if not target:
        raise BrowserLoginError(
            "未指定目标店铺：请在任务里提供 shop / 销售店铺，"
            "或设置 DOUDIAN_PUBLISH_SHOP"
        )
    t_ms = int(timeout_ms) if timeout_ms is not None else _timeout_ms()

    # 点登录后弹窗可能稍晚出现；对齐影刀「请选择店铺」可见再选
    deadline_appear = time.time() + min(12.0, t_ms / 1000.0)
    while time.time() < deadline_appear and not account_shop_modal_visible(page):
        time.sleep(0.4)

    if not account_shop_modal_visible(page, timeout_ms=1500):
        log.info("步骤:无「请选择店铺」弹窗，跳过进主页前选店 shop=%s", target)
        return {
            "ok": True,
            "skipped": True,
            "mode": "process36",
            "shop": target,
            "reason": "no-account-modal",
        }

    log.info("步骤:进主页前选店(process36) shop=%s", target)
    _dismiss_retry_if_any(page)
    container = _role_list_container(page)

    items = page.locator(_SEL_ROLE_ITEM)
    # 列表也可能直接是 introName 节点（无 roleItem 包装）
    fallback_names = page.locator(
        ".auxo-modal-wrap [class*='introName'], "
        ".auxo-modal-wrap [class*='introname'], "
        "#ecom-login-account-modal [class*='introName'], "
        "#ecom-login-account-modal [class*='introname']"
    )

    deadline = time.time() + t_ms / 1000.0
    while time.time() < deadline:
        _dismiss_retry_if_any(page)
        try:
            n = items.count()
        except Exception:  # noqa: BLE001
            n = 0
        candidates: list[Any] = [items.nth(i) for i in range(n)]
        if not candidates:
            try:
                fn = fallback_names.count()
            except Exception:  # noqa: BLE001
                fn = 0
            candidates = [fallback_names.nth(i) for i in range(fn)]

        for item in candidates:
            text = _item_shop_text(item)
            if not shop_name_matches(text, target):
                continue
            _scroll_item_if_near_bottom(page, item, container)
            try:
                rpa_action(item.click, timeout=8000)
            except Exception as exc:  # noqa: BLE001
                log.warning("步骤:点击店铺失败 text=%r err=%s", text[:40], exc)
                continue
            _wait_logining_gone(page)
            log.info("步骤:process36 已点选店铺 matched=%r", text[:40])
            return {
                "ok": True,
                "skipped": False,
                "switched": True,
                "mode": "process36",
                "shop": target,
                "matched": text,
            }
        time.sleep(0.5)

    raise BrowserLoginError(
        f"未找到指定店铺：{target}，请确认当前账号是否开通该店"
    )


def _click_matching_role_items(
    page: Any, target: str, *, timeout_ms: int
) -> bool:
    """在当前页可见的 roleItem / introName 中点选目标店。"""
    _dismiss_retry_if_any(page)
    container = _role_list_container(page)
    items = page.locator(_SEL_ROLE_ITEM)
    fallback_names = page.locator(_SEL_INTRO_NAME)
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        try:
            n = items.count()
        except Exception:  # noqa: BLE001
            n = 0
        candidates: list[Any] = [items.nth(i) for i in range(n)]
        if not candidates:
            try:
                fn = fallback_names.count()
            except Exception:  # noqa: BLE001
                fn = 0
            candidates = [fallback_names.nth(i) for i in range(fn)]
        for item in candidates:
            text = _item_shop_text(item)
            if not shop_name_matches(text, target):
                continue
            _scroll_item_if_near_bottom(page, item, container)
            try:
                rpa_action(item.click, timeout=8000)
                _wait_logining_gone(page)
                return True
            except Exception:  # noqa: BLE001
                continue
        time.sleep(0.5)
    return False


def _select_shop_in_list(page: Any, target: str, *, timeout_ms: int) -> bool:
    """顶栏切店后的列表点选（复用 process36 列表逻辑）。"""
    if account_shop_modal_visible(page, timeout_ms=1200):
        try:
            got = select_account_shop(page, target, timeout_ms=timeout_ms)
            return not bool(got.get("skipped"))
        except BrowserLoginError:
            return False
    return _click_matching_role_items(page, target, timeout_ms=timeout_ms)


def ensure_target_shop(page: Any, shop: str) -> dict[str, Any]:
    """已登录商家主页时，按任务 ``shop`` 切到目标店（对照影刀 process44）。

    典型场景：Profile / Cookie 已是登录态，打开后台却落在**其他店铺**；
    用任务参数 ``shop``（或 ``销售店铺``）与顶栏当前店名比对后切换。

    顺序
    ----
    1. 读顶栏当前店名；已匹配 ``shop`` → 不切，直接返回
    2. 点顶栏当前店 / 用户中心 →「切换店铺」等入口（process44）
    3. 在账户列表里点目标店（process35/36 同类列表逻辑）

    若页面上仍残留填码后的「请选择店铺」弹窗，则先点选该弹窗（少见兜底）。
    正常短信登录路径里，进主页前的选店应已由 ``ensure_phone_sms_login`` 完成。
    """
    log = get_logger("doudian.browser.shop_switch")
    target = (shop or "").strip()
    if not target:
        raise BrowserLoginError(
            "未指定目标店铺：请在任务里提供 shop / 销售店铺，"
            "或设置 DOUDIAN_PUBLISH_SHOP"
        )

    timeout_ms = _timeout_ms()
    current = read_current_shop_name(page)
    log.info(
        "步骤:已登录态核对店铺 current=%r task.shop=%r",
        current or "-",
        target,
    )
    if shop_name_matches(current, target):
        log.info("步骤:当前已是任务店铺，跳过切店")
        return {
            "ok": True,
            "switched": False,
            "shop": target,
            "current": current,
            "via": "already-on-target",
        }

    # 少见：登录弹窗尚未关掉（一般应在填码阶段处理完）
    if account_shop_modal_visible(page, timeout_ms=1500):
        picked = select_account_shop(page, target, timeout_ms=timeout_ms)
        time.sleep(1.0)
        current2 = read_current_shop_name(page)
        return {
            "ok": True,
            "switched": True,
            "shop": target,
            "current": current2 or current,
            "previous": current,
            "via": "account-modal-leftover",
            "detail": picked,
        }

    # 主路径：已登录但当前店 ≠ 任务 shop → 顶栏切店（process44）
    log.info("步骤:顶栏切店(process44) → %s", target)
    opened = _click_first_visible(
        page,
        [
            ".headerShopName",
            "[class*='headerShopName']",
            "#compass-shop-header",
            "[class*='usercenter']",
            "[class*='shopheaderwrapper']",
            "text=已登录店铺",
            "text=当前登录店铺",
        ],
        timeout_ms=timeout_ms,
    )
    if not opened:
        log.info("步骤:未点到顶栏店铺，尝试直接找切换入口/列表")
    else:
        time.sleep(0.8)

    switched_entry = _click_first_visible(
        page,
        [
            "text=切换组织/店铺",
            "text=切换店铺",
            "text=切换数据视角",
            "[class*='switchAccount']",
            "[class*='switchaccount']",
            ".switchAccount",
        ],
        timeout_ms=timeout_ms,
    )
    if switched_entry:
        time.sleep(0.8)

    if not _select_shop_in_list(page, target, timeout_ms=timeout_ms):
        raise BrowserLoginError(
            f"未找到指定店铺：{target}，请确认当前账号是否开通该店"
        )

    time.sleep(1.5)
    current2 = read_current_shop_name(page)
    if current2 and not shop_name_matches(current2, target):
        time.sleep(2.0)
        current2 = read_current_shop_name(page)

    log.info(
        "步骤:切店完成 previous=%r current=%r task.shop=%r",
        current or "-",
        current2 or "-",
        target,
    )
    return {
        "ok": True,
        "switched": True,
        "shop": target,
        "current": current2 or current,
        "previous": current,
        "via": "process44",
    }
