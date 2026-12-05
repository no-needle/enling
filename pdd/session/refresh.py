# -*- coding: utf-8 -*-
"""按店铺刷新拼多多登录态（手动 CLI 与调度任务共用同一段逻辑）。

为什么要单独一层
----------------
登录态新鲜度决定「上架能不能跑」，但它有两个触发入口：

1. **手动**：人坐在电脑前想立刻刷一下某个店 —— ``python -m pdd session refresh``；
2. **调度**：飞书店铺队列投递任务 —— ``apps/pdd_session_refresh``。

两条入口必须走完全相同的校验（否则手动刷出来的 Cookie 可能没验过店铺身份），
所以逻辑放这里，``apps`` 与 ``cli`` 都只做薄包装，不再各写一套。

一次刷新的完整链路
------------------
1. ``ShopDirectory.resolve(shop)``：拿店铺在飞书里的登录凭据与验证手机号；
2. ``_binding()``：从账号索引里找到**唯一**绑定该店铺的会话别名 + CDP 地址；
3. ``_refresh_lock()``：系统文件锁串行同一账号，避免两个进程同时写同一份 Cookie；
4. 读本地 Cookie 做只读探针（``probe_cookies``：带 Cookie 打身份接口，看返回的店铺名）；
5. 探针有效 → 只附着浏览器做一次 snapshot；
   探针失效 → ``password_login``（有接码源就自动补短信码，没有就把页面完全留给操作人）；
6. 候选 Cookie 再做**一次独立探针**，服务端确认店铺身份一致才 ``write_payload`` 落盘。

只有走到第 6 步的 Cookie 才会被写进会话文件，所以「写进去的」一定验证过。

``force=True`` 的含义
--------------------
跳过第 4 步的本地探针，把「本地 Cookie 是否有效」当成未知，强制走浏览器重新采集/登录。
用它解决「本地文件看着没过期、但服务端已经掉线」这种探针判不出来的情况。
注意 force 之后**不会**回退到「本地仍有效」分支（``local`` 是 None），
浏览器起不来就直接报 ``browser_unavailable``，不伪装成功。

依赖
----
- 标准库 ``contextlib``：锁的上下文管理，异常也释放；
- 标准库 ``datetime``：记录最近一次探活的本地带时区时间；
- 标准库 ``os``：区分 Windows(``msvcrt``) / POSIX(``fcntl``) 两种文件锁；
- ``requests.RequestException``：只用来把网络异常归类成 ``refresh_unavailable``，
  不把响应正文抄进日志（可能带账号信息）；
- ``playwright.sync_api.Error``：浏览器异常同理，只记类型；
- ``common.runlog``：步骤日志（``logs/`` 下与其它任务同一套文件）；
- ``common.feishu.auth.FeishuApiError``：飞书读店铺凭据失败时归类用。
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import os
from typing import Any

from playwright.sync_api import Error as BrowserError
from requests import RequestException

from common.feishu.auth import FeishuApiError
from common.runlog import get_logger

from . import _shop_browser as merchant
from ._shop_directory import RefreshProblem, ShopDirectory
from .import_cookies import cookies_to_session_payload
from .store import AccountStore, STATUS_ACTIVE

# 日志名与调度任务名区分开：这里记的是「刷新技术细节」，调度侧记的是「任务结果」。
LOG_NAME = "pdd.session.refresh"


@contextmanager
def _refresh_lock(path):
    """同一账号的刷新用系统文件锁串行。

    为什么不只用线程锁：刷新可能是「调度器进程」和「人手敲的 CLI」同时发生，
    必须跨进程。Windows 用 ``msvcrt.locking`` 的字节范围锁，POSIX 用 ``fcntl.flock``；
    锁文件常驻不删，避免删掉后两个进程各拿一把「不同的锁」。
    """
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt  # Windows 字节范围锁可以跨 Python 进程协调同店任务。

            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise RefreshProblem("refresh_in_progress") from None
        else:
            import fcntl  # POSIX 用独占非阻塞文件锁提供相同语义。

            try:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RefreshProblem("refresh_in_progress") from None
        yield


def _binding(store, shop):
    """在账号索引里找到唯一绑定该店铺的会话别名。

    校验三点，任一点不满足就报错而不是「随便挑一个」：
    1. 恰好一条账号的 ``shop_name`` 等于飞书店铺名（兼容旧索引里的别名写法）；
    2. 该账号登记了 ``cdp_url``；
    3. 没有第二个账号占用同一个 CDP 端口（否则会刷到别人店里）。
    """
    accounts = store.list_accounts()
    matches = [m for m in accounts if m.shop_name == shop]
    if not matches:
        # 兼容旧索引中「哇爱-旗舰店」这类别名；名称仅选择候选文件，
        # 真正的绑定必须等待服务端返回与飞书完全一致的店铺名。
        matches = [m for m in accounts if not m.shop_name and
                   m.alias.replace("-", "") == shop.replace("-", "")]
    if len(matches) != 1:
        raise RefreshProblem("binding_ambiguous" if matches else "binding_missing")
    meta = matches[0]
    if not meta.cdp_url:
        raise RefreshProblem("browser_binding_missing")
    from urllib.parse import urlsplit

    if any(m.alias != meta.alias and m.cdp_url and urlsplit(m.cdp_url).port == urlsplit(meta.cdp_url).port
           for m in accounts):
        raise RefreshProblem("browser_binding_ambiguous")
    return meta


def _refresh(shop, store, directory, *, force=False):
    """刷新一个店铺，返回 ``(summary_dict, alias)``；失败抛 ``RefreshProblem``。

    :param force: 跳过本地 Cookie 探针，强制走浏览器重新采集/登录。
    """
    selection = directory.resolve(shop)
    meta = _binding(store, shop)
    path = store.path_for(meta.alias)
    with _refresh_lock(path.with_suffix(".refresh.lock")):
        # 先读已验证文件。损坏、无权读取和平台明确掉线分别处理。
        old = store.load_payload(meta.alias) if path.exists() else {}
        cookies = old.get("cookies", [])
        # force 时把 local 直接置 None：既是「不做本地探针」，也是「不允许回退到本地有效」。
        local = None if force else merchant.probe_cookies(cookies, shop, meta.mall_id)
        try:
            with merchant.bound_browser(meta.cdp_url, launch=local is None) as ctx:
                identity = merchant.browser_identity(ctx, shop, meta.mall_id)
                relogged = False
                if identity is None:
                    if local:
                        raise RefreshProblem("browser_signed_out")
                    identity = merchant.password_login(
                        ctx, shop, meta.mall_id, lambda: directory.credentials(selection),
                        read_phone=lambda: directory._verification_phone(selection),
                        account_record=selection[1],
                        # 短信挑战：接码源已配置才自动补码并点「获取验证码」；
                        # 没配置（None）就一个按钮都不点，完全留给操作人。
                        read_sms=(merchant.read_sms_code if merchant.sms_source_ready() else None),
                    )
                    relogged = True
                fresh = merchant.browser_snapshot(ctx)
                # 再用候选 Cookie 进行独立的 HTTP 探测，捕获切店和读取中途失效。
                confirmed = merchant.probe_cookies(fresh, shop, identity["mall_id"] or meta.mall_id)
                if not confirmed:
                    raise RefreshProblem("candidate_expired")
                fresh = confirmed.get("cookies", fresh)
                if not any(c["name"] == "PASS_ID" for c in fresh):
                    raise RefreshProblem("candidate_expired")
                payload = cookies_to_session_payload(fresh)
                # 公共导入器只保留传统字段。这里保留浏览器提供的期限和安全属性。
                payload["cookies"] = fresh
                saved = store.write_payload(meta.alias, payload, shop_name=shop,
                                            mall_id=identity["mall_id"] or meta.mall_id,
                                            cdp_url=meta.cdp_url, status=STATUS_ACTIVE,
                                            error="", checked=True, merge=False)
                return _summary(shop, "relogged" if relogged else "refreshed", saved), meta.alias
        except RefreshProblem as exc:
            if str(exc) not in {"browser_unavailable", "browser_signed_out"} or not local:
                raise
            if "cookies" in local and local["cookies"] != cookies:
                # 浏览器不可用时，服务端仍可能通过只读探测轮换票据。
                fresh = local["cookies"]
                if not any(c["name"] == "PASS_ID" for c in fresh):
                    raise RefreshProblem("candidate_expired") from None
                payload = cookies_to_session_payload(fresh)
                payload["cookies"] = fresh
                saved = store.write_payload(meta.alias, payload, checked=True, status=STATUS_ACTIVE)
                return _summary(shop, "valid_local_only", saved), meta.alias
            # 历史会话已经通过服务端身份验证，可供同店上架；保留原刷新时间。
            checked = store.update_meta(meta.alias, checked_at=datetime.now().astimezone().isoformat(),
                                        status=STATUS_ACTIVE, last_error="")
            return _summary(shop, "valid_local_only", checked), meta.alias


def _summary(shop, status, meta):
    """统一返回体：CLI 直接打印，调度侧原样塞进任务结果。"""
    return {"ok": True, "shop": shop, "status": status, "cookie_count": meta.cookie_count,
            "checked_at": meta.checked_at, "refreshed_at": meta.updated_at}


def _execute(shop, *, force=False):
    """``_refresh`` 的容错外壳：把异常翻成 ``{"ok": False, "status": ...}``。

    为什么吞异常：CLI 要给人看一句话结论，调度器要 ack 一条失败结果；
    两边都不需要 traceback（而且异常里可能带请求上下文）。
    """
    from common.envload import load_envs

    load_envs("pdd")
    shop = shop.strip() if isinstance(shop, str) else ""
    try:
        if not shop:
            raise RefreshProblem("shop_required")
        directory = ShopDirectory()
        try:
            return _refresh(shop, AccountStore(), directory, force=force)
        finally:
            directory.http.close()
    except RefreshProblem as exc:
        status = str(exc)
    except (RequestException, FeishuApiError, BrowserError, OSError, ValueError, KeyError):
        # 浏览器异常和 HTTP 异常可能带请求上下文，只输出错误类别。
        status = "refresh_unavailable"
    get_logger(LOG_NAME).warning("步骤:刷新未完成 status=%s", status)
    return {"ok": False, "shop": shop, "status": status}, None


def refresh_shop(shop: str, *, force: bool = False) -> dict[str, Any]:
    """按飞书店铺名刷新登录态，返回结果 dict（不抛异常）。

    这是给 CLI 用的稳定入口：``ok=False`` 时看 ``status`` 就知道下一步做什么。
    """
    result, _ = _execute(shop, force=force)
    return result


def known_shops(store: AccountStore | None = None) -> list[str]:
    """索引里登记过 ``shop_name`` 的店铺（去重，保持插入顺序）。"""
    store = store or AccountStore()
    shops: list[str] = []
    for meta in store.list_accounts():
        name = (meta.shop_name or "").strip()
        if name and name not in shops:
            shops.append(name)
    return shops


def refresh_all(*, force: bool = False) -> list[dict[str, Any]]:
    """把索引里所有已绑定店铺名的账号各刷一遍。"""
    return [refresh_shop(shop, force=force) for shop in known_shops()]


def feishu_shops() -> list[str]:
    """列飞书「销售店铺」表里渠道=拼多多的店铺名（给 ``--list-shops`` 用）。

    为什么要读飞书而不是只读本地索引：``_refresh`` 用**飞书店铺名**去查账号密码，
    名字差一个字（``哇爱旗舰店`` vs ``哇爱-旗舰店``）就会 ``shop_not_found``。
    让人手敲这种名字不现实，所以直接列出可选项。

    飞书没配（``PDD_SHOP_CONFIG_BASE`` 缺失）或接口不通时返回空列表，
    由 CLI 退到本地索引，而不是把整条命令判失败。
    """
    from common.envload import load_envs

    load_envs("pdd")
    directory = None
    try:
        directory = ShopDirectory()
        return directory.list_shop_names()
    except (RefreshProblem, RequestException, FeishuApiError, OSError, ValueError, KeyError):
        get_logger(LOG_NAME).warning("步骤:列飞书店铺失败")
        return []
    finally:
        if directory is not None:
            directory.http.close()
