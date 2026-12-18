# -*- coding: utf-8 -*-
"""``pdd_publish`` 的完整自动化入口（auto_run）：一次调用跑完「取数 → 上架」。

为什么不直接调 ``pipeline.publish_from_task_params``
--------------------------------------------------
``pipeline`` 只负责「拿到 task_params 之后怎么上架」。而真机跑通一条商品，
前面还有一整套**准备动作**，每一步都有坑（2026-12-05 全部踩过）：

======================  ====================================================
准备动作                 踩过的坑 / 结论
======================  ====================================================
① 注入 anti-content      风控查询接口（类目下钻 / 规格名 / 规格值 / 属性模板
                         / 运费模板）**必须**带它。缺了会回 40002/54001，
                         而且 ``client._with_retry`` 原来只在「已有凭证」时
                         刷新，导致干等 135 秒也过不去。
② 类目 cat_ids           必须**四级** ``[catId1, catId2, catId3, 0]``。
                         本地 ``category_map.json`` 只存末级，直接拿去保存会
                         被当成类目信息不完整。要在线下钻补全。
③ 规格值 spec_id         ``spec/by/name`` 的 ``name`` 是**规格值**（"洗护瓶"），
                         不是规格组名（"款式"）；``result`` 就是 ``spec_id``。
                         拿不到就用 ``spec_id=0 + is_custom=1``，平台回
                         ``13000005 规格的规格类型信息不一致``。
④ 属性模板 propertys_tid 必须真实 ``fetch_template`` 拿到，带 0 去保存必失败。
⑤ 素材目录分流           按子目录名认：``电脑端主图-其他素材`` / ``详情页切片``
                         / ``规格图`` / ``白底图``；``手机端主图`` / ``透明图``
                         拼多多不收。
⑥ 详情图双写             同一批图既进 ``gallery[].type=2``，又逐层写
                         ``decorationDetail``（priority 0 起），顺序必须一致。
======================  ====================================================

本模块把这些步骤**按正确顺序串好**，调用方只需要给「商品数据 + 店铺」，
换商品 / 换类目 / 换店铺都能直接跑。

用法
----
命令行（推荐）::

    python -m pdd.publish.auto_run --json pdd/.tmp/task_yinhui.json
    python -m pdd.publish.auto_run --json xxx.json --dry-run     # 只生成 body
    python -m pdd.publish.auto_run --json xxx.json --goods-id 1038547531530 \\
        --commit-id 207992943358                                  # 编辑已有草稿

代码里::

    from pdd.publish.auto_run import AutoRunOptions, auto_run

    report = auto_run(AutoRunOptions(task_param=payload["task_param"],
                                     shop="哇爱婴童用品旗舰店"))
    if not report["ok"]:
        print(report["block"])

依赖
----
- ``pdd.login.ensure_login`` / ``pdd.session.store``：按店铺加载会话。
- ``pdd.anti_content.ensure_anti_content``：现采 anti-content（走 CDP）。
- ``pdd.category_online.resolve_online``：类目名 → 四级 cat_ids。
- ``pdd.publish.images.split_asset_images``：素材目录分流。
- ``pdd.publish.feishu.prepare_images``：素材 zip 下载解压。
- ``pdd.publish.pipeline.publish_from_task_params``：上架主体。
"""

from __future__ import annotations

# dataclass：参数对象（几十个可选开关，用 dict 传容易写错键名）。
from dataclasses import dataclass, field

# json：报告与 --json 入参。
import json

# logging：只用于类型标注（实际 logger 走 common.runlog，这样步骤日志会进
# ``logs/pdd_publish/*.log``，Worker 排障时才看得到）。
import logging

# os：读 PDD_* 环境变量（CDP 地址、冷却秒数）。
import os

# pathlib：路径处理。
from pathlib import Path

# time：报告时间戳与节流。
import time

# typing：入参类型。
from typing import Any

from ..anti_content import ensure_anti_content
from ..category_online import clear_cache as clear_category_cache
from ..category_online import resolve_online
from ..client import PddClient
from .images import AssetImageError, split_asset_images
from .pipeline import (
    PublishError, PublishOptions, _PreflightError, _check_feishu_template,
    _select_spec_images, publish_from_task_params,
)
from .taskparam import normalize_doudian_task

__all__ = ["AutoRunOptions", "auto_run", "main"]

# 用仓库统一的 runlog（common.runlog.get_logger）而不是裸 logging：
# 裸 logger 不会挂到 ``logs/<job>/*.log`` 的文件 handler 上，
# 真机排障时 auto_run 的每一步都看不到（2026-12-05 踩过）。
from common.runlog import get_logger

logger = get_logger("pdd.auto_run")


@dataclass
class AutoRunOptions:
    """一次 auto_run 的入参。除 ``shop`` 外全部可选。"""

    # ── 商品数据（三选一）────────────────────────────────────────────
    # 上游准备节点产出的 task_param（抖店格式，含素材附件/规格模板_list/上架属性）
    task_param: dict[str, Any] | None = None
    # 只给飞书记录 id 也行：auto_run 会自己走抖店准备流程取数
    record_id: str | None = None
    # 给完整 payload（含 shop_info / record_id / task_param）时用这个
    payload: dict[str, Any] | None = None
    # 飞书表定位：不给就按 task_param 里的表名/环境变量（PDD_FEISHU_*）推
    app_token: str | None = None
    table_id: str | None = None
    # 飞书筛选公式（``CurrentValue.[上架状态] = "待上架"``），用于「捞一条待上架」
    feishu_filter: str | None = None

    # ── 店铺与账号 ─────────────────────────────────────────────────
    # shop：上架目标店铺（决定商品归哪家店）。
    shop: str | None = None
    # account：多账号 Session 别名（``pdd/.pdd_sessions/<别名>.json``）。
    # 拼多多有「店铺名」和「登录账号别名」不是一回事的场景（一个账号管多店），
    # 所以两者分开；不给 account 就用 shop 去反查别名。
    account: str | None = None
    cdp_url: str | None = None
    session_path: str | Path | None = None
    # auto_login：会话掉线时**自动刷新**。
    # ``ensure_login`` 的策略是「先探针、必要才登录」——已登录时只多一次只读请求，
    # 掉线了才开浏览器/走登录流程。关掉它就退化成「读文件即用」，
    # Cookie 一过期整单直接报「会话已过期」（2026-12-07 踩到）。
    auto_login: bool = True
    # 登录凭据（走账密登录时用）。
    # **注意：``login_account`` 是拼多多登录账号名（手机号/账号），
    # 不是 session 别名 ``pdd_哇爱旗舰店``**——两者完全不同，别混用。
    # 都不给就从环境变量 ``PDD_LOGIN_ACCOUNT`` / ``PDD_LOGIN_PASSWORD`` 取。
    login_account: str | None = None
    login_password: str | None = None
    # 登录用的手机号（走短信验证码时用），不给则取 PDD_LOGIN_PHONE。
    login_phone: str | None = None

    # ── 草稿复用 ───────────────────────────────────────────────────
    # 给了 goods_id + commit_id 就编辑已有草稿，不新建壳（避免后台堆空壳）
    goods_id: int | None = None
    goods_commit_id: str | None = None

    # ── 克隆路径 ───────────────────────────────────────────────────
    # 给源商品就先把它的提交单复制过来（规格/属性/详情图/短标题全部继承），
    # 再局部更新价格库存。某些类目自己造 spec_id 造不出来时这是唯一出路。
    clone_from: int | None = None
    clone_commit_id: str | None = None

    # ── 素材 ───────────────────────────────────────────────────────
    # 已经下载解压好的素材目录；不给就按 task_param 的「素材附件」现下
    asset_dir: str | Path | None = None
    # 素材下载后的落盘根目录（None = pdd/.tmp/assets/<record_id>）
    asset_root: str | Path | None = None

    # ── 类目 ───────────────────────────────────────────────────────
    # 显式给完整类目（A>B>C）；不给就按 task_param 的「完整类目」在线查
    catalog: str | None = None
    # 关掉在线查类目（只信本地映射 / task 里已有的 cat_id）
    offline_category: bool = False

    # ── 行为 ───────────────────────────────────────────────────────
    do_submit: bool = True
    # 线上校验（抓 `mobile.yangkeduo.com` 商品页判断是否在线）。
    # **默认关**：① 那个页面是前端渲染壳，HTML 里没有商品信息，任何 goods_id
    # 都长这样，判不出来（state 恒为 unknown）；② 上架流程只该碰商家后台
    # ``mms.pinduoduo.com``，不必为一次无效校验多开一个买家端页面。
    verify: bool = False
    # 只组装 body 落盘、不发 save/submit（用来核对字段）
    dry_run: bool = False
    report_path: str | Path | None = None
    # 图片上传间隔（秒，随机区间）；(0,0) 关掉
    upload_interval_sec: tuple[float, float] = (1.5, 3.0)

    # 报告里额外塞的东西（飞书回写、上游 task_id 之类）
    extra: dict[str, Any] = field(default_factory=dict)


# ─────────────────────────────────────────────────── 准备动作


def _sync_cookies_to_browser(cli: PddClient, *, cdp_url: str | None = None) -> dict[str, Any]:
    """把 Session 文件里的 Cookie 灌进已启动的 Chrome，并验证浏览器里确实登录了。

    为什么需要这一步
    ----------------
    ``ensure_login`` 的 ``mode=reuse`` 只做**一次 HTTP 探针**（拿磁盘 Cookie 请求
    一个只读接口），有效就返回，**全程不碰浏览器**。但后续上架链路要的
    ``anti-content`` 是从**浏览器发出的请求头**里抓的——

    - 浏览器是新拉起的 ``.chrome_automation_profile``：里面一条拼多多 Cookie 都没有，
      打开就是登录页，抓不到任何 ``mms.pinduoduo.com`` 请求；
    - 浏览器是旧的但 Cookie 早过期：同样停在登录页。

    两种情况下 ``capture_via_cdp`` 都会超时失败，然后类目/属性一路降级。

    所以这里把磁盘 Cookie 通过 CDP 注入浏览器（等价于人工登录后浏览器里的状态），
    再打开商家后台确认**没被踢回登录页**。注入是幂等的：重复跑只是覆盖同名 Cookie。

    :return: ``{"ok": bool, "cookie_count": int, "url": str, "reason": str}``
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:  # pragma: no cover
        return {"ok": False, "cookie_count": 0, "url": "", "reason": "未安装 playwright"}

    from ..anti_content import resolve_cdp_url_for_anti

    cdp = resolve_cdp_url_for_anti(cdp_url)

    # 转成 Playwright ``add_cookies`` 要的形状。
    # ``expires`` 为 -1（会话 Cookie）时 Playwright 要 None，传 -1 会报参数错误。
    cookies: list[dict[str, Any]] = []
    for c in cli.session.cookies:
        if not c.name:
            continue
        expires = c.expires
        cookies.append(
            {
                "name": c.name,
                "value": c.value or "",
                "domain": c.domain or ".pinduoduo.com",
                "path": c.path or "/",
                "expires": None if expires in (None, -1) else float(expires),
                "httpOnly": False,
                "secure": bool(c.secure),
                "sameSite": "Lax",
            }
        )
    if not cookies:
        return {"ok": False, "cookie_count": 0, "url": "", "reason": "Session 里没有 Cookie"}

    result: dict[str, Any] = {"ok": False, "cookie_count": len(cookies), "url": "", "reason": ""}
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(cdp)
            contexts = browser.contexts
            ctx = contexts[0] if contexts else browser.new_context()
            ctx.add_cookies(cookies)

            page = ctx.new_page()
            # 用商品列表页做验证：未登录会被 302 到 /login，已登录会停在 goods 页。
            page.goto(
                "https://mms.pinduoduo.com/goods/goods_list",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            page.wait_for_timeout(1500)
            url = page.url or ""
            result["url"] = url
            # 判定：URL 里带 /login 就是没登录；同时看一眼有没有 PASS_ID
            has_pass = any(c.get("name") == "PASS_ID" for c in ctx.cookies())
            logged_in = "/login" not in url.lower() and has_pass
            result["ok"] = logged_in
            if not logged_in:
                result["reason"] = "注入 Cookie 后浏览器仍停在登录页（Cookie 可能已失效）"
            try:
                page.close()
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 — 注入失败不阻断，交给后续环节报真因
        result["reason"] = "%s: %s" % (type(exc).__name__, exc)
    return result


def _ensure_browser(opts: AutoRunOptions, *, shop: str) -> dict[str, Any]:
    """拉起带 CDP 的 Chrome，返回 ``ensure_automation_chrome_cdp`` 的结果。

    为什么在**登录之前**做这一步
    ---------------------------
    登录和 anti-content 采集都要往同一个 CDP 端口上附着浏览器。谁先起谁负责，
    但顺序必须是「浏览器 → 登录 → 采集」：

    - 浏览器没起就调 ``ensure_login``：它能自己起（``auto_launch=True``），
      但用的是登录模块自己的 profile 逻辑，和后续 anti-content 采集用的可能
      不是同一个窗口；
    - 浏览器没起就采 anti-content：直接 ``ECONNREFUSED``，类目/属性全部降级。

    所以统一在这里起，后面两步都复用这个窗口。

    用 ``ensure_automation_chrome_cdp``（不是 ``ensure_chrome_cdp``）的原因：
    前者固定 ``.chrome_automation_profile`` + ``prefer_default_profile=False``，
    符合 AGENTS.md「运行期操作窗不得落日常 User Data」的硬性规定。
    只有一次性 Cookie 同步才允许读日常目录。

    起不来时**不抛**：让调用方继续走，后面的 ``ensure_login`` 会给出
    「连不上 CDP」这种更具体的错误，比在这里吞掉更有诊断价值。
    """
    try:
        from common.browser.launch import ensure_automation_chrome_cdp

        return ensure_automation_chrome_cdp(opts.cdp_url, auto_launch=True)
    except Exception as exc:  # noqa: BLE001 — 起不来不阻断，交给登录环节报真因
        logger.warning(
            "步骤:拉起浏览器失败 shop=%s %s: %s", shop, type(exc).__name__, exc
        )
        return {"launched": False, "cdp_url": opts.cdp_url}


def _strip_channel_suffix(text: str) -> str:
    """剥掉店铺名里带的**渠道后缀**，返回纯店铺名。

    为什么需要
    ----------
    飞书「销售店铺」列经常把渠道一起写进去：

        哇爱旗舰店_拼多多
        哇爱旗舰店-拼多多

    但 ``AccountStore`` 里登记的 shop_name 是 ``哇爱旗舰店``（不带渠道）。
    直接拿带后缀的串去匹配必然对不上，``normalize_alias`` 又会把它原样拼成
    ``pdd_哇爱旗舰店_拼多多``，然后报 ``session file not found``
    （2026-12-08 踩到）。

    只剥**已知渠道后缀**，不做模糊删除：店铺名本身可能就含下划线或数字，
    乱删会误伤。剥完是空串时保留原值。
    """
    value = str(text or "").strip()
    if not value:
        return value
    for suffix in (
        "_拼多多", "-拼多多", "拼多多",
        "_抖音", "-抖音", "抖音",
        "_抖店", "-抖店", "抖店",
        "_天猫", "-天猫", "天猫",
        "_淘宝", "-淘宝", "淘宝",
        "_快手", "-快手", "快手",
        "_小红书", "-小红书", "小红书",
    ):
        if value.endswith(suffix) and len(value) > len(suffix):
            return value[: -len(suffix)].strip(" -_")
    return value


def _login_account_shop_stem(text: str) -> str:
    """TaskHub 子账号常写成 ``店铺:角色``（如 ``哇爱旗舰店:数据员``）。

    Session 文件按店铺登记，冒号后的角色名不能进文件名；取出冒号前的店铺干名。
    """
    value = str(text or "").strip()
    if not value:
        return ""
    for sep in (":", "："):
        if sep in value:
            stem = value.split(sep, 1)[0].strip()
            if stem and stem != value:
                return stem
    return ""


def _account_alias_probes(text: str) -> list[str]:
    """生成别名查找候选：原串 → 去渠道后缀 → 子账号店铺干名 → 干名再去渠道。"""
    probes: list[str] = []
    for probe in (
        text,
        _strip_channel_suffix(text),
        _login_account_shop_stem(text),
        _strip_channel_suffix(_login_account_shop_stem(text)),
    ):
        value = str(probe or "").strip()
        if value and value not in probes:
            probes.append(value)
    return probes


def _resolve_account_alias(query: str) -> str:
    """把「店铺名 / 别名 / 显示名 / 店铺:角色」解析成 ``AccountStore`` 认可的那个别名。

    为什么需要这一步
    ----------------
    ``pdd/.pdd_sessions/accounts.json`` 里，账号是有三套名字的：

    .. code-block:: json

        "哇爱-旗舰店": {
          "alias": "哇爱-旗舰店",          ← 决定 session 文件名
          "display_alias": "哇爱-旗舰店",
          "shop_name": "哇爱旗舰店"        ← 拼多多后台显示的店铺名
        }

    而 ``PddClient(account=...)`` 只认 ``alias`` 去拼 ``<alias>.json``。
    业务数据里给的是**店铺名**（``哇爱旗舰店``，没有横杠），直接传下去就会
    找 ``哇爱旗舰店.json`` —— 而真实文件叫 ``哇爱-旗舰店.json``，于是报
    ``session file not found``（2026-12-07 踩到）。

    调度店铺账号还有 ``哇爱旗舰店:数据员`` 这种登录名；冒号后是角色，
    Session 仍按店铺登记。需先取冒号前干名再反查（2026-12-09）。

    解析顺序：**别名精确命中 → shop_name / display_alias 反查 → 店铺干名归一化**。
    未登记时也返回 ``normalize_alias(干名)``（例如 ``pdd_哇爱旗舰店``），
    绝不能把 ``店铺:角色`` 原样交给下游拼文件名。
    """
    text = str(query or "").strip()
    if not text:
        return text
    try:
        from ..session.store import AccountStore, normalize_alias

        store = AccountStore()
        probes = _account_alias_probes(text)
        # ① 别名精确命中：直接用（返回**归一化后**的写法，保证日志里看到的是
        #    磁盘上真名，而不是用户随手写的简写）。
        #
        #    先试原串，再试「剥掉渠道后缀 / 子账号干名」。顺序很重要：
        #    ``哇爱旗舰店_拼多多`` 归一化后是 ``pdd_哇爱旗舰店_拼多多``（不存在），
        #    剥掉 ``_拼多多`` 得 ``哇爱旗舰店`` → ``pdd_哇爱旗舰店``（存在）。
        #    2026-12-08 漏了这一步，直接报 session file not found。
        for probe in probes:
            if store.exists(probe):
                if probe != text:
                    logger.info("步骤:账号解析 %r -> 别名 %r（精确命中候选 %r）", text, normalize_alias(probe), probe)
                return normalize_alias(probe)
        # ② 按店铺名 / 显示名反查别名（大小写与空格差异也容忍）。
        #    注意 ``shop_name`` 存的是后台店铺名（``哇爱旗舰店``，没有横杠），
        #    和别名（``pdd_哇爱-旗舰店``）本来就不是一个东西，所以必须反查。
        #
        #    **还要再试一次「剥掉渠道后缀 / 子账号干名」**：飞书「销售店铺」常写成
        #    ``哇爱旗舰店_拼多多``；TaskHub 账号常写成 ``哇爱旗舰店:数据员``。
        for probe in probes:
            target = probe.replace(" ", "").lower()
            for meta in store.list_accounts():
                for candidate in (meta.alias, meta.display_alias, meta.shop_name):
                    if candidate and candidate.replace(" ", "").lower() == target:
                        logger.info(
                            "步骤:账号解析 %r -> 别名 %r（按 %r 命中）",
                            text,
                            meta.alias,
                            candidate,
                        )
                        return meta.alias
        # ③ 索引里没登记、磁盘也还没有文件：仍返回**归一化店铺干名**。
        #    绝不能把 ``哇爱旗舰店:数据员`` 原样交给 PddClient——旧版
        #    ``normalize_alias`` 会把冒号换成下划线，去找不存在的
        #    ``pdd_哇爱旗舰店_数据员.json``；现在 normalize 已剥角色，这里
        #    再明确用最佳 probe，方便缺文件时走 auto_login 写到正确路径。
        preferred = next(
            (p for p in (
                _strip_channel_suffix(_login_account_shop_stem(text)),
                _login_account_shop_stem(text),
                _strip_channel_suffix(text),
                text,
            ) if str(p or "").strip()),
            text,
        )
        normalized = normalize_alias(preferred)
        if normalized != text:
            logger.info("步骤:账号解析 %r -> 别名 %r（未登记，按店铺干名归一化）", text, normalized)
        return normalized
    except Exception as exc:  # noqa: BLE001 — 解析失败就退回原值，让上层报原始错误
        logger.warning("步骤:账号解析失败（沿用原值 %r）%s: %s", text, type(exc).__name__, exc)
    # 异常路径也尽量剥角色，避免落到错误文件名。
    try:
        from ..session.store import normalize_alias as _norm

        return _norm(text)
    except Exception:  # noqa: BLE001
        return text


def _make_sms_code_provider(phone: str | None):
    """给 ``ensure_login(code_provider=...)`` 造一个「查库取短信验证码」的回调。

    拼多多账号登录的完整链路是**三段**，任一段都可能拦人：

    1. 账号 + 密码
    2. **图形验证码**——由 ``pdd.login.default_captcha_solver`` 截图后送云码
       （``common.jfbym``）识别，不需要这里插手；
    3. **短信二次验证**——即本函数负责的那段。

    第 3 段以前是空的（``code_provider=None``），所以登录一旦弹短信就只能等到
    超时，然后报「自动刷新也失败了」。现在接上公共接码 ``common.sms``：
    它轮询 MySQL 里的接码表，只认「点获取验证码之后」收到的新短信，
    默认 10 次 × 6 秒，够覆盖运营商延迟。

    :param phone: 接收验证码的手机号（``PDD_LOGIN_PHONE``）。为空时返回 None——
        没有手机号查库无从谈起，让 ``ensure_login`` 保持原来的「等人手动输」行为。
    :return: 无参回调，返回验证码字符串；取不到返回空串
        （``_apply_sms_verify`` 会按「没拿到」处理，不会把空串填进输入框）。
    """
    target = str(phone or "").strip()
    if not target:
        return None

    def _provider() -> str:
        try:
            from common.sms import wait_sms_code

            code = wait_sms_code(target) or ""
            if code:
                logger.info("步骤:短信接码成功 phone=%s code=****", target[-4:])
            else:
                logger.warning("步骤:短信接码未取到 phone=%s", target[-4:])
            return code
        except Exception as exc:  # noqa: BLE001 — 接码失败不该中断登录流程
            logger.warning("步骤:短信接码异常 %s: %s", type(exc).__name__, exc)
            return ""

    return _provider


def _prepare_client(opts: AutoRunOptions, shop: str) -> PddClient:
    """建 client 并加载店铺会话。

    **这里刻意不注入 anti-content。** ``client.apply_anti_content`` 会把
    ``anti-content`` / ``x-visit-time`` / ``referer`` 一起挂成全局请求头，
    而那份 referer（``/goods/list``）只对风控查询类接口有效；挂上去之后
    图片上传（``galerie`` 的签名 / 入口 / 收图三个接口）会被判
    ``48143 非法请求``（2026-12-05 踩到：dry-run 之外的第一次真跑就挂在这）。

    需要 anti-content 的地方各自负责注入并及时清掉：
    - :func:`_resolve_category`：在线下钻类目，用完就清；
    - ``pipeline`` 内部：规格名 / 规格值 / 属性模板 / 运费模板撞频控时，
      ``_refresh_anti`` 现采一份再重试（那会儿图片已经传完了）。
    """
    # Session 别名：payload 显式给的 account 优先；否则拿店铺名去反查别名
    # （店铺名和别名经常不同名，见 :func:`_resolve_account_alias` 的说明）。
    alias = _resolve_account_alias(opts.account or shop)
    cli = PddClient(
        account=alias,
        auto_persist=False,
        session_path=opts.session_path,
    )
    try:
        cli.load_session()
    except (FileNotFoundError, OSError, ValueError) as exc:
        # Session 还没有：默认开启 auto_login 时不在这里硬拦——后面
        # ensure_login 会用 shop_info / 环境变量凭据开浏览器登录，并把
        # Cookie 写到**店铺干名**对应的路径（2026-12-09：以前在这里抛错，
        # 导致「哇爱旗舰店:数据员」永远走不到自动登录）。
        if opts.auto_login:
            logger.warning(
                "步骤:Session 文件尚不存在 alias=%s path=%s（将走自动登录）%s",
                alias,
                cli.session_path,
                exc,
            )
        else:
            available: list[str] = []
            try:
                from ..session.store import AccountStore

                for meta in AccountStore().list_accounts():
                    label = meta.alias
                    if meta.shop_name and meta.shop_name != meta.alias:
                        label += "（店铺名 %s）" % meta.shop_name
                    available.append(label)
            except Exception:  # noqa: BLE001 — 列不出来就只报路径
                pass
            hint = "；已登记的账号：" + "、".join(available) if available else ""
            raise PublishError(
                "店铺「%s」解析出的账号别名是 %r，但读不到它的 Session 文件（%s）。%s\n"
                "修法二选一：\n"
                "  ① 同步浏览器 Cookie：python -m pdd session sync-browser --account \"%s=9222\"\n"
                "  ② 直接用已登记的别名：--account %s"
                % (
                    shop,
                    alias,
                    exc,
                    hint,
                    shop,
                    available[0].split("（")[0] if available else alias,
                )
            ) from exc
    cookies = len(list(cli.session.cookies))
    logger.info("步骤:会话就绪 shop=%s alias=%s Cookie=%d", shop, alias, cookies)

    # ── 浏览器与登录态（顺序：先起浏览器 → 再确认登录 → 没登录才登录）────
    #
    # **为什么必须先起浏览器**（2026-12-07 杰哥指出顺序反了）
    # ------------------------------------------------------
    # 上架链路的「类目在线下钻 / 规格名 / 属性模板 / 运费模板」全都要
    # ``anti-content``，而 anti-content 只能从**已登录的浏览器**里现采。
    #
    # 早先的顺序是「磁盘 Cookie 有效就直接开跑，等真撞了 40002 才临时连 CDP」，
    # 于是：浏览器没开 → connect ECONNREFUSED 9222 → 采集失败 → 类目退回本地映射
    # → 属性拿不全 → 后面一路将就。更糟的是浏览器刚拉起来时**还没有登录态**，
    # 页面停在登录页，抓不到任何 mms.pinduoduo.com 的请求头。
    #
    # 现在的顺序：
    #   ① ``ensure_automation_chrome_cdp``  把带 --remote-debugging-port 的 Chrome 拉起来
    #   ② ``ensure_login``                  探针查登录态；有效就复用，失效就自动登录
    #      （它会用同一个 CDP，在已开的窗口里走账密 / 短信验证码流程）
    #   ③ 两步都过了才返回 client，后续链路才有 anti-content 可用
    #
    # 关掉 ``auto_login`` 就整段跳过（离线调试 / 已有外部浏览器时用）。
    if opts.auto_login:
        launched = _ensure_browser(opts, shop=shop)
        logger.info(
            "步骤:浏览器就绪 cdp=%s 本次新起=%s",
            launched.get("cdp_url") or opts.cdp_url or "(默认)",
            launched.get("launched"),
        )

        # 浏览器起好了，但多半还没有登录态（新 profile 是干净的）。
        # 先把磁盘 Cookie 灌进去，让浏览器和 Session 文件同步。
        synced = _sync_cookies_to_browser(cli, cdp_url=opts.cdp_url)
        logger.info(
            "步骤:浏览器-Cookie 同步 ok=%s 注入=%d url=%s",
            synced.get("ok"),
            synced.get("cookie_count", 0),
            (synced.get("url") or "")[:70],
        )
        if not synced.get("ok"):
            logger.warning(
                "步骤:浏览器未登录（%s），接下来会走登录流程", synced.get("reason") or "未知原因"
            )

        try:
            from ..login import PddLoginError, ensure_login

            # 短信验证码来源：**数据库接码**（``common.sms.wait_sms_code``）。
            #
            # 为什么必须显式传：``ensure_login`` 的 ``code_provider`` 默认 None，
            # 不传的话登录遇到短信二次验证只能干等到超时，最后走人工兜底——
            # 等于「自动登录」只做了一半（2026-12-08 补上）。
            #
            # 只在有手机号时才构造：没手机号无从查库。接码内部自带轮询
            # （默认 10 次 × 6 秒）和「只认点击之后的新短信」时间窗，
            # 所以直接包成同步回调即可。
            _login_phone = opts.login_phone or (os.getenv("PDD_LOGIN_PHONE") or "").strip() or None
            _code_provider = _make_sms_code_provider(_login_phone)

            summary = ensure_login(
                session_path=cli.session_path,
                cdp_url=opts.cdp_url,
                # **不要传 account=alias**：那个参数是「拼多多登录账号名」
                # （手机号 / 登录 ID），不是 session 别名。传错会拿
                # ``pdd_哇爱旗舰店`` 去当账号填进登录表单（2026-12-07 修正）。
                # 不传时 ensure_login 自己读 PDD_LOGIN_ACCOUNT。
                account=opts.login_account,
                password=opts.login_password,
                phone=_login_phone,
                # 图形验证码由 ensure_login 默认的 cloud-code 识别处理；
                # 这里补的是**短信验证码**（二次验证），两者是不同环节。
                code_provider=_code_provider,
                # **浏览器没登录就强制登录**，别让 ``mode=reuse`` 短路掉。
                # ``ensure_login`` 的 reuse 判据是「磁盘 Cookie 的 HTTP 探针有效」，
                # 而我们要的是「**浏览器里**已登录」（anti-content 从浏览器抓）。
                # 两者不等价：磁盘 Cookie 可能有效但浏览器 profile 是干净的，
                # 此时必须真的走一遍登录，否则后面采集必失败。
                force=not synced.get("ok"),
            )
            # ``ensure_login`` 返回 ``{ok, mode, session, cookie_count, token_present, probe}``：
            #   mode=reuse         —— 探针证明磁盘 Session 还有效，什么都没动
            #   mode=browser-login —— 开了浏览器重新登录，**会话文件已被重写**
            mode = str(summary.get("mode") or "")
            fresh = int(summary.get("cookie_count") or 0)
            logger.info(
                "步骤:登录探针 mode=%s ok=%s Cookie=%d->%d",
                mode,
                summary.get("ok", True),
                cookies,
                fresh or cookies,
            )
            # **把「实际用了哪种登录方式」打出来**（2026-12-09 加）。
            #
            # 之前只打 mode / Cookie 数，看不出走的是账号密码还是手机号短信登录——
            # 排查「是不是拿手机号登录了」只能去翻 ``ensure_login`` 的内部结构，
            # 现场看不到。``_apply_password_login`` 和 ``_apply_phone_login``
            # 都把填表细节放在 ``summary["auto"]`` 里：
            #
            #   账号密码：account_filled / password_filled / captcha_solved
            #   短信登录：phone_filled / code_sent / code_filled
            #
            # 这里按关键字判定走的是哪条路，并把选择器与成败一并落日志。
            auto = summary.get("auto") or {}
            if isinstance(auto, dict) and auto:
                if auto.get("account_filled") is not None:
                    route = "账号密码"
                elif auto.get("phone_filled") is not None:
                    route = "手机号短信"
                elif auto.get("qr_clicked") is not None:
                    route = "扫码"
                else:
                    route = "未知"
                logger.info(
                    "步骤:登录方式 route=%s account_filled=%s password_filled=%s "
                    "phone_filled=%s code_filled=%s challenge_rounds=%s sms_required=%s",
                    route,
                    auto.get("account_filled"),
                    auto.get("password_filled"),
                    auto.get("phone_filled"),
                    auto.get("code_filled"),
                    auto.get("challenge_rounds"),
                    (auto.get("sms_verify") or {}).get("sms_required"),
                )
                # 账号没填进去是硬伤：后面必然登录失败，但要等超时才报，
                # 中间那 600 秒看着像「卡住了」。这里提前告警并带上选择器。
                if auto.get("account_filled") is False or auto.get("phone_filled") is False:
                    logger.warning(
                        "步骤:登录表单没填进去 route=%s account_selector=%r "
                        "password_selector=%r phone_selector=%r tab_clicked=%s hint=%s",
                        route,
                        auto.get("account_selector"),
                        auto.get("password_selector"),
                        auto.get("phone_selector"),
                        auto.get("account_tab_clicked"),
                        auto.get("account_tab_hint") or auto.get("hint"),
                    )
            # 浏览器登录过 → **无条件重读**（2026-12-07 修）。
            # 之前只比 Cookie **条数**：而浏览器重登最常见的结果就是「同名 Cookie
            # 换值、条数不变」，于是被判成"没变"，发布继续拿旧票据（43001）。
            # ``ensure_login`` 用的是它自己的 PddClient，新票据只在磁盘上，
            # 不重读这里就永远是旧会话。
            if mode.startswith("browser") or (fresh and fresh != cookies):
                cli.load_session()
                cookies = len(list(cli.session.cookies))
            elif summary.get("probe") is False:
                logger.warning("步骤:登录探针未通过但也未刷新成功，继续尝试")
        except PddLoginError as exc:
            raise PublishError(
                "店铺「%s」的登录态已失效，自动刷新也失败了：%s\n"
                "手工兜底：python -m pdd session sync-browser --account \"%s=9222\""
                % (shop, exc, shop)
            ) from exc
        except Exception as exc:  # noqa: BLE001 — 探针本身出错不该阻断上架
            logger.warning("步骤:登录探针异常（继续用现有 Cookie）%s: %s", type(exc).__name__, exc)

    if not cookies:
        raise PublishError(
            "店铺「%s」没有可用 Cookie（alias=%r，path=%s）。"
            "可自动登录（payload.shop_info.accounts 需有 login_id/password），"
            "或手工同步：python -m pdd session sync-browser --account \"%s=9222\""
            % (shop, alias, cli.session_path, shop)
        )
    return cli



def _with_anti(cli: PddClient, cdp_url: str | None, fn: Any) -> Any:
    """临时挂上 anti-content 执行 ``fn``，**无论成败都清掉**。

    ``apply_anti_content(None)`` 会同时清掉 ``x-visit-time`` / ``referer``，
    不留残余（三者必须成对出现，只清密文同样会 48143）。
    """
    injected = False
    try:
        anti = ensure_anti_content(cdp_url, force_refresh=True)
        cli.apply_anti_content(anti)
        injected = True
        logger.info("步骤:临时挂上 anti-content 长度=%d", len(anti.value))
    except Exception as exc:  # noqa: BLE001 — 采不到就让接口自己去撞频控重试
        logger.warning(
            "步骤:anti-content 采集失败 %s: %s", type(exc).__name__, exc
        )
    try:
        return fn()
    finally:
        if injected:
            cli.apply_anti_content(None)


def _prepare_assets(
    opts: AutoRunOptions,
    task: dict[str, Any],
    *,
    record_id: str | None,
) -> None:
    """把素材准备好，并把四类图位写进 ``task``（值可能是本地路径或 URL）。

    优先级：
    1. ``opts.asset_dir`` 已给 → 直接分流；
    2. ``task["图片目录"]`` 已有 → 直接分流；
    3. 有「素材附件」→ 下载解压再分流；
    4. 都没有 → 保持原样（可能 task 里已经写好了 URL）。
    """
    work: Path | None = None
    if opts.asset_dir:
        work = Path(opts.asset_dir)
    elif folder := str(task.get("图片目录") or task.get("资料文件夹地址") or task.get("asset_root") or "").strip():
        # 与正式流水线使用相同的目录别名，预览也能读到飞书解压后回填的路径。
        work = Path(folder)
    elif task.get("素材附件") or task.get("选择素材"):
        from .feishu import prepare_images

        root = Path(opts.asset_root) if opts.asset_root else None
        if root is not None and record_id:
            root = root / record_id
        work = prepare_images(task, work_dir=root)
        logger.info("步骤:素材已下载解压 %s", work)

    if work is None or not work.is_dir():
        logger.info("步骤:没有本地素材目录，沿用 task 里已有的图片字段")
        return

    # 统一转绝对路径：下面写进 task 的是**完整路径**，而 pipeline 那边会把
    # 相对路径按 ``asset_dir`` 再拼一次，相对路径会拼成
    # ``asset/asset/电脑端主图/01.jpg`` 从而报「图片不存在」（2026-12-05 踩到）。
    work = work.expanduser().resolve()

    try:
        image_set = split_asset_images(work)
    except AssetImageError as exc:
        logger.warning("步骤:素材分流失败，退回全目录扫描 %s", exc)
        task["图片目录"] = str(work)
        # 散图兜底没有识别出规格图目录。预览不能拿任务里残留的旧清单补图。
        task["规格图"] = []
        return

    task["图片目录"] = str(work)
    task["主图"] = [str(p) for p in image_set.mains]
    # 详情首图复用电脑主图，后面接素材包的切片。
    cover = image_set.mains[:1]
    detail_paths = cover + [path for path in image_set.details if path not in cover]
    task["详情图"] = [str(path) for path in detail_paths]
    task["规格图"] = [str(p) for p in image_set.specs]
    if image_set.white is not None:
        task["白底图"] = str(image_set.white)
    # 详情图本地路径留着：写 decorationDetail 楼层要量真实宽高
    task["_详情图本地"] = list(task["详情图"])
    logger.info("步骤:素材分流 %s", image_set.summary())


def _resolve_category(
    opts: AutoRunOptions,
    task: dict[str, Any],
    cli: PddClient,
) -> None:
    """补全四级 ``cat_id`` / ``cat_ids`` / ``cats``。

    平台要求 ``cat_ids`` 是 ``[一级, 二级, 三级, 0]``；本地映射表只存末级，
    直接拿去保存会被判类目信息不完整。所以**优先在线下钻**，失败才退回
    本地映射（那样至少 cat_id 是对的）。
    """
    if task.get("cat_ids") and len(task.get("cat_ids") or []) >= 3 and task.get("cat_id"):
        logger.info("步骤:类目沿用 task 里已有的 cat_ids=%s", task.get("cat_ids"))
        return

    text = str(
        opts.catalog
        or task.get("完整类目")
        or task.get("渠道类目")
        or task.get("渠道类目-可选")
        or ""
    ).strip()

    if text and not opts.offline_category:
        clear_category_cache()

        def _lookup() -> dict[str, Any]:
            try:
                return resolve_online(cli, full_path=text) or {}
            except Exception as exc:  # noqa: BLE001 — 在线失败退本地映射
                logger.warning(
                    "步骤:类目在线解析失败（转本地映射）%s: %s", type(exc).__name__, exc
                )
                return {}

        # 类目下钻是风控查询，临时挂 anti-content；用完 _with_anti 会清掉，
        # 避免污染后面的图片上传（48143）。
        resolved = _with_anti(cli, opts.cdp_url, _lookup)
        if resolved.get("cat_id"):
            task["cat_id"] = int(resolved["cat_id"])
            task["cat_ids"] = list(resolved.get("cat_ids") or [resolved["cat_id"]])
            if resolved.get("cats"):
                task["cats"] = list(resolved["cats"])
            logger.info(
                "步骤:类目在线解析 %s -> cat_id=%s cat_ids=%s",
                text,
                task["cat_id"],
                task["cat_ids"],
            )
            return

    # 本地映射兜底：只有末级 cat_id，cat_ids 也补成 [末级]；保存时平台可能仍
    # 报类目不完整，所以打警告提示人工补 catalog。
    if text:
        from ..category import cat_ids_for

        ids = cat_ids_for(text)
        if ids:
            task.setdefault("cat_id", ids[-1])
            task.setdefault("cat_ids", list(ids))
            logger.warning(
                "步骤:类目只有本地映射 cat_id=%s（cat_ids=%s 可能不是四级，"
                "保存若报类目不完整请显式传 catalog）",
                task["cat_id"],
                task["cat_ids"],
            )
            return

    logger.warning("步骤:没解析出类目，保存很可能失败（缺 cat_id）")


def _dump_body(task: dict[str, Any], cli: PddClient, opts: AutoRunOptions) -> dict[str, Any]:
    """dry-run：只组装 body 不提交，方便逐字段核对。

    **不上传图片**：本地路径就地替换成占位 URL。dry-run 的目的只是看 body
    结构（字段数 / skus / gallery / decorationDetail），真上传既慢又占额度。
    代价是 body 里的图片地址是假的，不能拿去直接保存。
    """
    from .commit import build_body
    from .pipeline import build_draft_from_task_params

    def as_url(value: str) -> str:
        text = str(value or "").strip()
        if not text:
            return ""
        if text.startswith(("http://", "https://")):
            return text
        # 本地路径 → 占位 URL（保留文件名，方便在 body 里认出是哪张图）
        return "https://img.pddpic.com/dry-run/%s" % Path(text).name

    for key in ("主图", "详情图", "规格图"):
        task[key] = [as_url(u) for u in (task.get(key) or [])]
    if task.get("白底图"):
        task["白底图"] = as_url(task["白底图"])

    draft = build_draft_from_task_params(
        task,
        goods_id=int(opts.goods_id or 0),
        goods_commit_id=str(opts.goods_commit_id or ""),
        client=cli,
    )
    return build_body(draft)


# ─────────────────────────────────────────────────── 主流程


def auto_run(opts: AutoRunOptions) -> dict[str, Any]:
    """跑完一条商品的上架，返回报告 dict（``ok`` / ``block`` / ``steps``）。

    流程与每步的坑见模块 docstring。失败时报告里一定有 ``block``，
    可以直接喂给 Worker 上报。
    """
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    report: dict[str, Any] = {
        "ok": False,
        "started_at": started,
        "dry_run": bool(opts.dry_run),
        "steps": [],
        "block": [],
    }

    def step(name: str, **detail: Any) -> None:
        entry = {"step": name, "at": time.strftime("%Y-%m-%d %H:%M:%S"), **detail}
        report["steps"].append(entry)
        logger.info("步骤:%s %s", name, json.dumps(detail, ensure_ascii=False)[:300])

    try:
        # ── ① 解析入参 ─────────────────────────────────────────────
        payload = dict(opts.payload or {})
        task = dict(opts.task_param or payload.get("task_param") or {})

        # 店铺：显式 opst.shop > payload.shop_info.name > payload.shop >
        # task 里的 shop / 销售店铺（``--task-params-file`` 是纯 task_param
        # 文件，店铺只在业务字段里，不给这层兜底就取不到）。
        shop = str(
            opts.shop
            or (payload.get("shop_info") or {}).get("name")
            or payload.get("shop")
            or task.get("shop")
            or task.get("销售店铺")
            or ""
        ).strip()
        if not shop:
            raise PublishError(
                "必须给店铺名（opts.shop / payload.shop_info.name / task['销售店铺']）"
            )

        record_id = str(opts.record_id or payload.get("record_id") or task.get("记录id") or task.get("record_id") or "").strip()

        # ── ② 取数（task_param 为空时走抖店准备流程）──────────────────
        if not task:
            if not (record_id or opts.feishu_filter):
                raise PublishError("task_param 与 record_id / feishu_filter 至少给一个")
            from .feishu import load_task_params

            record_id, task = load_task_params(
                record_id or None,
                app_token=opts.app_token,
                table_id=opts.table_id,
                filter=opts.feishu_filter,
                with_assets=False,
            )
            step("load_task_params", record_id=record_id, fields=len(task))

        report["record_id"] = record_id
        state = str(task.get("上架状态") or "").strip()
        if payload.get("force_republish"):
            task["_force_republish"] = True
        goods_text = str(task.get("商品ID") or "").strip()
        has_goods = goods_text.isdigit() and int(goods_text) > 0
        if state == "已上架" and not payload.get("force_republish"):
            logger.info("步骤:已有商品记录，跳过再次提交 status=%s", state)
            report["skip_reason"] = f"商品状态为{state}，本次跳过提交"
            report["ok"] = True
            report["skipped"] = True
            report["block"] = []
            return report
        if state in {"待核验", "审核中", "已下架"} and not has_goods and not payload.get("force_republish"):
            logger.info("步骤:状态%s且没有商品ID，不重新提交", state)
            report["skip_reason"] = f"飞书状态为{state}，没有商品ID，未重新提交"
            report["error"] = report["skip_reason"]
            report["ok"] = False
            report["skipped"] = True
            report["reconciled"] = True
            report["block"] = [report["skip_reason"]]
            return report

        # ── ③ 抖店字段归一化（标题/类目/素材/价格兜底）────────────────
        task = normalize_doudian_task(task, client=None, with_assets=False)
        step("normalize", title=str(task.get("商品标题") or "")[:36])

        # ── ④ 建 client + 注入 anti-content ────────────────────────
        cli = _prepare_client(opts, shop)
        step("anti_content", ok=True)

        # ── ⑤ 素材：分流（或下载后分流）────────────────────────────
        _prepare_assets(opts, task, record_id=record_id or None)
        step(
            "assets",
            mains=len(task.get("主图") or []),
            details=len(task.get("详情图") or []),
            specs=len(task.get("规格图") or []),
            white=bool(task.get("白底图")),
        )

        # ── ⑥ 类目：补四级 cat_ids ─────────────────────────────────
        _resolve_category(opts, task, cli)
        step(
            "category",
            cat_id=task.get("cat_id"),
            cat_ids=task.get("cat_ids"),
        )

        # ── ⑦ 草稿复用 ─────────────────────────────────────────────
        if opts.goods_id and opts.goods_commit_id:
            task["goods_id"] = int(opts.goods_id)
            task["goods_commit_id"] = str(opts.goods_commit_id)
            step("draft", mode="edit", goods_id=opts.goods_id, commit=opts.goods_commit_id)
        else:
            step("draft", mode="create")

        # ── ⑧ dry-run：只出 body ──────────────────────────────────
        if opts.dry_run:
            # 预览不走正式流水线。复用相同的文件名和飞书校验，保留路径以便按名绑定占位图。
            # 没有编辑 ID 时不为预览创建空商品，实时类目校验留到正式运行。
            task["规格图"] = _select_spec_images(task)
            task["_规格图本地"] = list(task["规格图"])
            _check_feishu_template(task, app_token=opts.app_token, table_id=opts.table_id, record_id=record_id)
            body = _dump_body(task, cli, opts)
            out = Path(opts.report_path or "pdd/.tmp/dry-run-body.json")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
            step(
                "dry_run_body",
                path=str(out),
                fields=len(body),
                skus=len(body.get("skus") or []),
                gallery=len(body.get("gallery") or []),
                decoration=len(body.get("decorationDetail") or []),
            )
            report["ok"] = True
            report["dry_run"] = True
            report["body_path"] = str(out)
            return report

        # ── ⑨ 上架主体（内部处理规格/属性/运费/详情图楼层）────────────
        popts = PublishOptions(
            do_submit=opts.do_submit,
            verify=opts.verify,
            allow_pending=True,
            # **不传 asset_dir**：素材已在 _prepare_assets 分流成绝对路径写进
            # task 的四个图位，pipeline 若再拿 asset_dir 当基准去拼相对路径，
            # 就会变成 ``asset_dir/asset_dir/...`` 从而报「图片不存在」。
            asset_dir=None,
            upload_interval_sec=opts.upload_interval_sec,
            # 克隆路径：给了源商品就先复制提交单再局部更新
            clone_from=opts.clone_from,
            clone_commit_id=opts.clone_commit_id,
            report_path=Path(opts.report_path or "pdd/.tmp/publish-auto-%s.json"
                             % time.strftime("%Y%m%d-%H%M%S")),
        )
        result = publish_from_task_params(
            task,
            options=popts,
            client=cli,
            record_id=record_id or None,
            app_token=opts.app_token,
            table_id=opts.table_id,
        )
        report.update({k: v for k, v in result.items() if k != "steps"})
        report["steps"].extend(result.get("steps") or [])
        report["ok"] = bool(result.get("ok"))
        return report

    except Exception as exc:  # noqa: BLE001 — 报告必须带错误返回
        # apps 在这里收到失败报告后统一回写一次。备注只传面向运营的原因，
        # 不将为了查询类目而申请的空草稿 ID 写到飞书「商品ID」。
        if isinstance(exc, _PreflightError):
            report["validation_error"] = str(exc)
        err = f"{type(exc).__name__}: {exc}"
        code = getattr(exc, "code", None)
        report["error"] = err
        report["error_code"] = code
        report["block"] = [str(err)]
        step("error", error=err[:300], code=code)
        return report
    finally:
        report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")


# ─────────────────────────────────────────────────── CLI


def main(argv: list[str] | None = None) -> int:
    """命令行入口：``python -m pdd.publish.auto_run --json task.json``。"""
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m pdd.publish.auto_run",
        description="拼多多上架一键跑：取数 → 分流 → 类目 → 规格 → 属性 → save → submit",
    )
    parser.add_argument("--json", help="上游 payload JSON（含 task_param / record_id / shop_info）")
    parser.add_argument("--record-id", help="飞书记录 id（--json 没给 task_param 时用）")
    parser.add_argument("--shop", help="店铺名（默认取 payload.shop_info.name）")
    parser.add_argument("--goods-id", type=int, help="编辑已有草稿的 goods_id")
    parser.add_argument("--commit-id", help="编辑已有草稿的 goods_commit_id")
    parser.add_argument("--asset-dir", help="已解压好的素材目录（跳过下载）")
    parser.add_argument("--catalog", help="完整类目 A>B>C（覆盖 payload 里的）")
    parser.add_argument("--cdp-url", help="Chrome 调试地址，默认 127.0.0.1:9222")
    parser.add_argument("--no-submit", action="store_true", help="只保存草稿，不提交")
    parser.add_argument("--dry-run", action="store_true", help="只生成 body 落盘，不保存不提交")
    parser.add_argument("--offline-category", action="store_true", help="不查在线类目，只用本地映射")
    parser.add_argument("--report", help="报告路径")
    args = parser.parse_args(argv)

    payload: dict[str, Any] = {}
    if args.json:
        payload = json.loads(Path(args.json).read_text(encoding="utf-8"))

    opts = AutoRunOptions(
        payload=payload or None,
        record_id=args.record_id,
        shop=args.shop,
        goods_id=args.goods_id,
        goods_commit_id=args.commit_id,
        asset_dir=args.asset_dir,
        catalog=args.catalog,
        cdp_url=args.cdp_url,
        do_submit=not args.no_submit,
        dry_run=args.dry_run,
        offline_category=args.offline_category,
        report_path=args.report,
    )

    report = auto_run(opts)
    print()
    print("=" * 70)
    print("ok      :", report.get("ok"))
    print("goods_id:", report.get("goods_id"))
    print("commit  :", report.get("goods_commit_id"))
    print("submitted:", report.get("submitted"))
    if report.get("block"):
        print("block   :", report["block"])
    print("步骤:")
    for s in report.get("steps") or []:
        detail = {k: v for k, v in s.items() if k not in ("step", "at")}
        print("  %-18s %s" % (s["step"], json.dumps(detail, ensure_ascii=False)[:140]))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
