# -*- coding: utf-8 -*-
"""拼多多商家后台登录：会话探针 → 浏览器登录 → Cookie 落盘。

为什么要这一层
--------------
拼多多商家后台没有可用的「纯接口账密登录」：登录页有人机校验（滑块/图形）、
``anti-content`` 反爬头、以及逐次下发的一次性挑战。硬啃登录接口的成本与稳定性
都不划算，所以本包沿用 ``bianjie`` / ``doudian`` 的成熟做法：

    浏览器登录（人 / 自动填手机号+短信码）→ 从浏览器取 Cookie → 落盘 Session
    → 之后所有业务接口只吃 Cookie，不再碰登录页

本模块把这条链路封装成三步，供 CLI 与 pipeline 直接调用：

1. ``probe_session``：用一个**只读**接口判断当前 Session 是否还有效（而不是等到
   发布到一半才发现 ``43001 会话已过期``）。
2. ``browser_login``：拉起 / 附着调试 Chrome，打开登录页，轮询 ``PASS_ID``，
   拿到就立刻同步成 ``pdd/.pdd_session.json``。
3. ``ensure_login``：先探针，有效直接返回；无效才走浏览器登录。

关键知识点
----------
- **``PASS_ID`` 是登录态本体**：它一出现就说明登录成功；过期时所有业务接口都返回
  ``43001``。``SUB_PASS_ID`` / ``SUB_SYSTEM_ID`` 只影响多店铺子账号的权限范围。
- **CDP（Chrome DevTools Protocol）**：``connect_over_cdp`` 附着到用户已经开着的
  Chrome，不新开浏览器、不丢登录态，也不用把密码交给脚本。
- **Cookie 的作用域**：从浏览器取到的是 ``.pinduoduo.com`` 全域 Cookie，主站
  ``mms.pinduoduo.com`` 与文件域 ``file.pinduoduo.com`` 都认它，这正是图片直传
  能只靠 Session 就跑通的原因。
- **探针为什么用素材接口**：``giraffe/mms/material/goodsMaterialInfo`` 是只读的，
  且对任意 ``goods_id`` 都返回成功结构（不存在就全 null），拿它当「ping」不会在
  店铺里留下任何痕迹。

标准库 / 第三方依赖
------------------
- ``os``：读 ``PDD_CHROME_CDP`` / ``PDD_LOGIN_TIMEOUT_SEC`` / ``PDD_LOGIN_PHONE``。
- ``time``：轮询等待登录完成。
- ``pathlib``：Session 路径。
- ``typing``：回调与返回值标注。
- ``playwright``（延迟导入）：``sync_playwright`` + ``connect_over_cdp`` 驱动浏览器。
  延迟导入是为了让不装 playwright 的调用方（例如只跑纯接口流程）也能 import 本模块。
"""

from __future__ import annotations

# logging：把登录过程写进 ``logs/{job}/`` 的运行日志。
#
# **为什么必须加**（2026-12-09）：本模块原先全靠 ``print`` 输出。交互式
# CLI 下看得见，但调度器把任务跑在子进程里，``print`` 进的是那个子进程的
# stdout，``common.runlog`` 只接管 ``app.*`` 的 logging —— 于是登录阶段
# **一条日志都不会落盘**。现场表现就是日志停在「接下来会走登录流程」
# 之后长时间空白，无法判断卡在起浏览器、填表单还是等验证码。
#
# 命名用 ``app.pdd.login`` 是为了落进 ``runlog`` 已配置的 ``app`` 树。
import logging

# os：读 PDD_* 环境变量（CDP 地址、登录超时、手机号）。
import os

# time：轮询 / 计算超时截止时间。
import time

# Path：Session 文件路径。
from pathlib import Path

# typing：code_provider 回调与返回摘要的类型标注。
from typing import Any, Callable

from common.browser import ChromeLaunchError, ensure_chrome_cdp
from common.browser.cdp import format_cdp_setup_help as browser_format_cdp_setup_help

from .client import (
    DEFAULT_API_BASE,
    DEFAULT_DOMAIN,
    DEFAULT_SESSION_PATH,
    PddApiError,
    PddClient,
    TOKEN_COOKIE_NAME,
)
from .material import get_goods_material
from .session.import_cookies import (
    SessionImportError,
    cookies_to_session_payload,
    import_cookie_header,
    write_session_payload,
)

# 登录页 / 首页（对齐影刀 process74 / process73 打开的地址）。
DEFAULT_LOGIN_URL = "https://mms.pinduoduo.com/login/"
DEFAULT_HOME_URL = "https://mms.pinduoduo.com/home/"

# 登录过程的日志出口。
#
# 名字用 ``app.pdd.login`` 才能落进 ``common.runlog`` 已配置的 ``app`` 日志树；
# 用 ``__name__``（读作 ``pdd.login``）不会被 runlog 的 handler 接住，
# 这也是本模块原先「登录阶段一行日志都没有」的直接原因（2026-12-09 修）。
logger = logging.getLogger("app.pdd.login")

# ``print`` 在调度器子进程里进的是 stdout，runlog 不收，落不到日志文件。
# 保留 ``print`` 是为了 CLI 前台还能看到即时反馈，但关键节点必须同时走 logger。

# 探针用的 goods_id：随便一个不存在的 ID 都会返回「成功但全 null」，
# 不读也不写任何真实商品。
PROBE_GOODS_ID = 1

# 这些业务码代表「登录态没了」，是触发重新登录的信号。
# 43001 会话已过期（实测）；40001/43002 是历史上出现过的同义码，一并归入。
SESSION_EXPIRED_CODES = frozenset({43001, 43002, 40001})

# URL 里出现这些片段，说明还停在登录相关页面。
_LOGIN_URL_HINTS = ("/login", "passport", "verify", "captcha")

# 登录页元素选择器：拼多多改版频繁，所以每个语义给一组候选，逐个尝试。
# 都失败不让流程崩，而是转成「请在打开的浏览器里手动完成」的提示——
# 人工兜底永远比脆弱的 DOM 断点可靠。
# 2026-12-01 实测登录页（mms.pinduoduo.com/login）首屏是「账号名/手机号 + 密码 +
# 图形验证码 + 登录」，没有短信登录 tab；选择器按这个结构写的。
_SELECTORS = {
    # 登录方式切换（2026-12-01 实测：页面顶部两个 tab「扫码登录 | 账号登录」）
    "qr_tab": (
        'text=扫码登录',
        'div:has-text("扫码登录")',
    ),
    "account_tab": (
        'text=账号登录',
        'text=密码登录',
        'text=账号密码登录',
        'div:has-text("账号登录")',
        'div:has-text("密码登录")',
        '[class*="accountLogin"]',
        '[class*="passwordLogin"]',
    ),
    # 账号密码登录（主路径）
    "account": (
        'input[placeholder*="账号名"]',
        'input[placeholder*="手机号"]',
        'input[type="text"]',
    ),
    "password": (
        'input[placeholder*="密码"]',
        'input[type="password"]',
    ),
    "captcha_input": (
        'input[placeholder*="验证码"]',
        'input[placeholder*="图片"]',
    ),
    # 短信二次验证（账号登录成功后可能要求的手机验证码）
    "sms_code": (
        'input[placeholder*="短信验证码"]',
        'input[placeholder*="验证码"]',
        'input[placeholder*="短信"]',
    ),
    "sms_send": (
        'text=发送短信验证码',
        'text=获取验证码',
        'text=发送验证码',
    ),
    "submit": (
        # 顺序=优先级。拼多多不同弹层/不同版本的提交按钮文案不一样：
        #   账号密码登录页 → 「登录」
        #   短信二次验证弹层 → 「确定」/「确认」/「验证」
        #   部分新版只有一个箭头图标 → 用 type=submit 兜
        'button[type="submit"]',
        'button:has-text("登录")',
        'div[role="button"]:has-text("登录")',
        'button:has-text("确定")',
        'button:has-text("确认")',
        'button:has-text("验证")',
        'button:has-text("提交")',
        'div[role="button"]:has-text("确定")',
        'div[role="button"]:has-text("确认")',
        'text=登录',
        'text=确定',
        'text=确认',
    ),
    "refresh_captcha": (
        "text=点击刷新",
        'img[title*="刷新"]',
    ),
    # 短信登录（部分账号/子账号会看到该 tab）
    "sms_tab": (
        'text=短信登录',
        'text=验证码登录',
    ),
    "phone": (
        'input[placeholder*="手机号"]',
        'input[placeholder*="手机"]',
        'input[type="tel"]',
        'input[name="username"]',
        "#usernameId",
    ),
    "send_code": (
        'text=发送验证码',
        'button:has-text("发送验证码")',
        'text=获取验证码',
        'button:has-text("获取验证码")',
    ),
    "code": (
        'input[placeholder*="验证码"]',
        'input[placeholder*="短信"]',
        'input[name="code"]',
    ),
}

__all__ = [
    "DEFAULT_LOGIN_URL",
    "DEFAULT_HOME_URL",
    "PROBE_GOODS_ID",
    "SESSION_EXPIRED_CODES",
    "PddLoginError",
    "resolve_cdp_url",
    "cookies_have_pass_id",
    "url_looks_like_login",
    "probe_session",
    "session_is_valid",
    "default_captcha_solver",
    "default_slider_solver",
    "browser_login",
    "ensure_login",
    "login_with_cookie",
]


class PddLoginError(Exception):
    """登录链路失败（CDP 连不上 / 等待超时 / Cookie 里没有 PASS_ID）。"""


# ────────────────────────────────────────────────────────────── 基础工具


def resolve_cdp_url(cdp_url: str | None = None) -> str:
    """CDP 地址：显式参数 → ``PDD_CHROME_CDP`` → 全局默认 ``127.0.0.1:9222``。"""
    from common.defaults import resolve_cdp_url as _resolve

    return _resolve(cdp_url, os.getenv("PDD_CHROME_CDP"))


def resolve_login_url(login_url: str | None = None) -> str:
    """登录页地址：显式参数 → ``PDD_LOGIN_URL`` → 常量。"""
    return (login_url or os.getenv("PDD_LOGIN_URL") or DEFAULT_LOGIN_URL).strip() or DEFAULT_LOGIN_URL


def resolve_home_url(home_url: str | None = None) -> str:
    """登录成功后的落地页：显式参数 → ``PDD_HOME_URL`` → 常量。"""
    return (home_url or os.getenv("PDD_HOME_URL") or DEFAULT_HOME_URL).strip() or DEFAULT_HOME_URL


def cookies_have_pass_id(cookies: list[dict[str, Any]]) -> bool:
    """Cookie 列表里是否有非空的 ``PASS_ID``（= 已登录）。"""
    for item in cookies:
        if str(item.get("name") or "") != TOKEN_COOKIE_NAME:
            continue
        if str(item.get("value") or "").strip():
            return True
    return False


def url_looks_like_login(url: str) -> bool:
    """当前页是否还停留在登录/人机校验页。"""
    text = (url or "").lower()
    return any(hint in text for hint in _LOGIN_URL_HINTS)


def _format_cdp_help() -> str:
    return browser_format_cdp_setup_help(cookie_cli_hint="python -m pdd session import-cookie")


# ────────────────────────────────────────────────────────────── 会话探针


def probe_session(client: PddClient | None = None) -> dict[str, Any]:
    """用只读接口探一下当前登录态，返回 ``{"ok": bool, ...}``。

    约定：
    - ``ok=True``：Session 可用；
    - ``ok=False`` 且 ``expired=True``：Cookie 过期，需要重新登录；
    - ``ok=False`` 且 ``expired=False``：网络/其它错误（不要盲目重新登录，
      否则会把「网络抖动」当成「掉登录」，反复打断业务）。
    """
    own = client is None
    if own:
        # auto_persist=False：探针是**只读**动作，绝不能因为一次失败的请求
        # 把「空 Cookie」写回磁盘覆盖掉还能用的 Session（真机上踩过：
        # 文件被写成 cookies=[] 后，后续每次探针都在自我延续这个空文件）。
        client = PddClient(auto_persist=False)
        try:
            client.load_session()
        except (OSError, ValueError, FileNotFoundError) as exc:
            return {"ok": False, "expired": True, "reason": f"session 文件不可用: {exc}"}

    # 内存里没有 Cookie 就别发请求了：结果必然是 43001，还会触发落盘覆盖。
    if not list(client.session.cookies):
        return {"ok": False, "expired": True, "reason": "Session 里没有 Cookie"}
    try:
        get_goods_material(client, PROBE_GOODS_ID)
    except PddApiError as exc:
        code = getattr(exc, "code", None)
        return {
            "ok": False,
            "expired": code in SESSION_EXPIRED_CODES,
            "code": code,
            "reason": str(exc),
        }
    except Exception as exc:  # noqa: BLE001 — 网络异常不应等同于掉登录
        return {"ok": False, "expired": False, "reason": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "expired": False, "reason": "ok"}


def session_is_valid(
    *,
    session_path: str | Path | None = None,
) -> bool:
    """便捷判断：指定 Session 文件是否仍然有登录态。"""
    client = PddClient(auto_persist=False)
    try:
        client.load_session(session_path)
    except (OSError, ValueError, FileNotFoundError):
        return False
    return bool(probe_session(client).get("ok"))


# ────────────────────────────────────────────────────────── 浏览器登录


def _connect(cdp: str, *, navigate_url: str | None = None):
    """附着 CDP 并返回 ``(playwright, browser, page)``，调用方负责关闭。

    取第一个 context 的第一个 page；没有 page 就新建。可选导航到登录页。
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - 环境缺依赖时给明确指引
        raise PddLoginError("缺少 playwright。请执行: python -m pip install playwright") from exc

    pw = sync_playwright().start()
    try:
        browser = pw.chromium.connect_over_cdp(cdp)
    except Exception as exc:
        pw.stop()
        raise PddLoginError(
            f"连不上 CDP {cdp!r}。\n{_format_cdp_help()}\n原始错误: {exc}"
        ) from exc

    contexts = list(browser.contexts)
    if not contexts:
        browser.close()
        pw.stop()
        raise PddLoginError("CDP 浏览器没有可用 context，请先打开一个网页再重试。")

    context = contexts[0]
    pages = list(context.pages)
    page = pages[0] if pages else context.new_page()
    if navigate_url:
        try:
            page.goto(navigate_url, wait_until="domcontentloaded", timeout=60_000)
        except Exception as exc:
            browser.close()
            pw.stop()
            raise PddLoginError(f"打开 {navigate_url} 失败: {exc}") from exc
    return pw, browser, page


def _collect_cookies(browser: Any) -> list[dict[str, Any]]:
    """把浏览器所有 context 的 Cookie 拉平成列表。"""
    collected: list[dict[str, Any]] = []
    for ctx in browser.contexts:
        for cookie in ctx.cookies():
            collected.append(dict(cookie))
    return collected


def _try_fill(page: Any, selectors: tuple[str, ...], value: str, timeout_ms: int = 8000) -> str | None:
    """按候选选择器逐个试填，返回命中的选择器（都没命中返回 None）。"""
    for selector in selectors:
        try:
            page.fill(selector, value, timeout=timeout_ms)
            return selector
        except Exception:  # noqa: BLE001 — 换下一个候选
            continue
    return None


def _try_click(page: Any, selectors: tuple[str, ...], timeout_ms: int = 8000) -> str | None:
    """按候选选择器逐个试点击，返回命中的选择器。

    **两段式点击**（2026-12-08 修正）：先按原样 ``page.click(sel)``，失败再用
    ``locator(sel).first.click()`` 兜一次。

    为什么需要第二段：``page.click`` 是 **strict 模式**——一个选择器如果匹配到
    多个元素（``text=登录`` 会同时命中页面顶部的「账号登录」页签、「欢迎登录」
    标题和真正的登录按钮），它直接抛 strict violation，而不是点第一个。
    于是 ``_apply_sms_verify`` 填完验证码后点不动登录按钮，函数返回
    ``submit_clicked=False``，表现就是「验证码填进去了但没提交」。

    ``.first`` 是 Playwright 的「取第一个匹配」语义，正好符合我们要的行为：
    候选选择器按优先级排好，第一个匹配到的通常就是目标元素。常见文案切换
    （「登录」/「确定」/「确认」）靠 ``_SELECTORS`` 里的顺序保证命中。
    """
    for selector in selectors:
        try:
            page.click(selector, timeout=timeout_ms)
            return selector
        except Exception:  # noqa: BLE001 — strict violation / 未命中，进第二段
            pass
        try:
            locator = page.locator(selector)
            if locator.count() > 0:
                locator.first.click(timeout=timeout_ms)
                return f"{selector} >> first"
        except Exception:  # noqa: BLE001 — 换下一个候选
            continue
    return None


def _find_captcha_image(page: Any) -> Any | None:
    """找图形验证码那张 <img>。

    拼多多的验证码图没有稳定 class，但尺寸特征很明显（约 98×32，来自
    ``promotion.pddpic.com/promo/mms/...``）。所以用 JS 按「小尺寸 + 图片域名」
    扫一遍，比写死 CSS 选择器更耐改版。
    """
    try:
        handle = page.evaluate_handle(
            """() => {
                const imgs = Array.from(document.images);
                return imgs.find(e => {
                    const src = (e.src || '');
                    const small = e.naturalWidth <= 200 && e.naturalHeight <= 80
                                  && e.width >= 40 && e.height >= 16;
                    const host = src.includes('pddpic.com') || src.includes('yangkeduo');
                    const notIcon = !(e.className || '').toString().includes('icon');
                    return small && host && notIcon;
                }) || null;
            }"""
        )
        element = handle.as_element()
        return element
    except Exception:  # noqa: BLE001 — 页面还没渲染出来等情况，交给上层降级
        return None


def _find_slider_nodes(page: Any) -> tuple[Any, Any] | None:
    """探测页面上是否出现**双图缺口滑块**，返回 ``(背景图元素, 滑块手柄元素)``。

    为什么不能只靠文字识别
    ----------------------
    拼多多登录的人机校验是**双图缺口滑块**（2026-12-14 杰哥确认），不是
    字母数字图。原来 ``default_captcha_solver`` 只做「截图 → 云码文字识别 →
    填输入框」，那套在这里完全无效：滑块没有输入框，要的是**按住手柄拖动**。

    判定思路（DOM 结构会改版，所以按「结构 + 尺寸特征」而不是具体 class）：
    - 手柄：宽高都在 24–90px 之间、可拖动的元素，class/id 里带 slider/drag/btn
    - 背景：同一容器里明显更大的图（宽度 ≥ 手柄的 2.5 倍）

    返回 None 表示「没看到滑块」，调用方回退到文字识别路径——两种形态都留着，
    免得平台灰度时又卡死。
    """
    try:
        handle = page.evaluate_handle(
            """() => {
                const all = Array.from(document.querySelectorAll('div,span,img,button'));
                const hasWord = (el, words) => {
                    const s = ((el.className || '') + ' ' + (el.id || '')).toString().toLowerCase();
                    return words.some(w => s.includes(w));
                };
                // ① 手柄：小方块 + class 带 slider/drag/btn 语义
                const handles = all.filter(el => {
                    const r = el.getBoundingClientRect();
                    if (r.width < 24 || r.width > 90 || r.height < 24 || r.height > 90) return false;
                    if (r.width < r.height * 0.6) return false;
                    return hasWord(el, ['slider', 'drag', 'slide-btn', 'handler', 'thumb']);
                });
                if (!handles.length) return null;
                const handle = handles[0];
                const hRect = handle.getBoundingClientRect();
                // ② 背景图：同容器内更宽的那张（或 canvas）
                const box = handle.closest('div') || handle.parentElement;
                if (!box) return { handle, background: null };
                const cands = Array.from(box.querySelectorAll('img,canvas'));
                let best = null, bestW = 0;
                for (const el of cands) {
                    const r = el.getBoundingClientRect();
                    if (r.width > bestW && r.width >= hRect.width * 2.5) { best = el; bestW = r.width; }
                }
                return { handle, background: best };
            }"""
        )
        obj = handle.as_element()
        if obj is None:
            return None
        # JSHandle 里分别取两个元素；取不到就当没识别出来
        bg = None
        try:
            bg_handle = handle.evaluate_handle("o => o.background")
            bg = bg_handle.as_element()
        except Exception:  # noqa: BLE001
            bg = None
        return obj, bg
    except Exception:  # noqa: BLE001 — 页面没渲染完/不是滑块，一律当没有
        return None


def _solve_slider_challenge(page: Any, *, steps: dict[str, Any]) -> bool:
    """解一次双图缺口滑块；成功返回 True。

    两条路，和腾讯滑块同一套策略：

    1. **本地 OpenCV 匹配**（``common.captcha.solve_double_slider``）——
       免费、快，但要求环境装了 numpy/opencv；
    2. **云码双图**（``recognize_slider_pair_distance``，type ``22222``）——
       兜底，只要 token 在就能用。

    本地优先是因为滑块经常要连试好几次，每次都走云码既慢又费积分。
    """
    found = _find_slider_nodes(page)
    if found is None:
        return False
    handle_el, bg_el = found
    steps["slider_found"] = True

    # ── ① 本地匹配 ──────────────────────────────────────────────
    if bg_el is not None:
        try:
            from common.captcha import solve_double_slider

            result = solve_double_slider(
                page,
                background=bg_el,
                slider=handle_el,
                retry=3,
                settle_sec=1.0,
            )
            steps["slider_mode"] = "local"
            steps["slider_result"] = result
            if result and result.get("dx") is not None:
                steps["slider_dx"] = result.get("dx")
                logger.info("步骤:拼多多滑块已拖动（本地匹配）dx=%s", result.get("dx"))
                return True
        except Exception as exc:  # noqa: BLE001 — 没装 cv2 / 匹配失败，退云码
            steps["slider_local_error"] = "%s: %s" % (type(exc).__name__, exc)
            logger.warning("步骤:滑块本地匹配失败，改用云码 %s: %s", type(exc).__name__, exc)

    # ── ② 云码双图 ──────────────────────────────────────────────
    try:
        from common.captcha import human_drag

        slide_png = handle_el.screenshot()
        # 背景图拿不到时，用整个滑块容器截图（云码对裁切容忍度尚可）
        if bg_el is not None:
            bg_png = bg_el.screenshot()
        else:
            bg_png = slide_png
        distance = default_slider_solver(slide_png, bg_png)
        steps["slider_mode"] = "jfbym"
        steps["slider_distance"] = distance
        # 手柄自身有宽度：云码给的是「缺口在背景图里的 x」，实际拖动量要减去
        # 手柄左边缘到背景图左边缘的偏移，否则会多拖半个手柄的宽度。
        offset = 0.0
        try:
            hb = handle_el.bounding_box()
            bb = bg_el.bounding_box() if bg_el is not None else None
            if hb and bb:
                offset = float(hb.get("x", 0)) - float(bb.get("x", 0))
        except Exception:  # noqa: BLE001
            offset = 0.0
        dx = max(6.0, float(distance) - offset)
        human_drag(page, handle_el, dx)
        steps["slider_dx"] = dx
        logger.info("步骤:拼多多滑块已拖动（云码）distance=%.1f offset=%.1f dx=%.1f",
                    float(distance), offset, dx)
        return True
    except Exception as exc:  # noqa: BLE001 — 两条路都失败，降级人工
        steps["hint"] = "滑块自动拖动失败（%s: %s），请手动拖动" % (
            type(exc).__name__, exc)
        return False


def default_slider_solver(slide_image: Any, background_image: Any) -> float:
    """云码双图缺口：返回水平拖动距离（像素）。"""
    from common.jfbym import JfbymClient
    from common.jfbym.types import SLIDER_GAP_PAIR

    client = JfbymClient()
    if not client.token_configured:
        raise PddLoginError(
            "未配置云码 token（根 .env 的 JFBYM_TOKEN），无法识别滑块缺口"
        )
    tid = (os.getenv("PDD_SLIDER_TYPE") or SLIDER_GAP_PAIR).strip() or SLIDER_GAP_PAIR
    return client.recognize_slider_pair_distance(
        slide_image=slide_image,
        background_image=background_image,
        type_id=tid,
    )


def default_captcha_solver(
    page: Any,
    *,
    type_id: str | None = None,
) -> str:
    """默认图形验证码识别：截图验证码元素 → 云码（``common.jfbym``）识别。

    为什么截图而不是取 ``img.src``：验证码是短时效的一次性图，直接下载 URL 可能
    拿到已经失效的那张；截图拿到的是浏览器里正在显示的那张，与服务端会话一致。

    ``type_id`` 默认 ``10110``（通用字母数字），可用 ``PDD_CAPTCHA_TYPE`` 覆盖。
    """
    from common.jfbym import JfbymClient
    from common.jfbym.types import COMMON_ALPHA

    element = _find_captcha_image(page)
    if element is None:
        raise PddLoginError("页面上找不到图形验证码图片，无法自动识别")

    image = element.screenshot()
    client = JfbymClient()
    if not client.token_configured:
        raise PddLoginError(
            "未配置云码 token（根 .env 的 JFBYM_TOKEN），无法自动识别图形验证码；"
            "请在打开的浏览器窗口里手动输入验证码"
        )
    tid = (type_id or os.getenv("PDD_CAPTCHA_TYPE") or COMMON_ALPHA).strip() or COMMON_ALPHA
    return client.recognize(image, type_id=tid).strip()


def _captcha_input_selector(page: Any) -> str | None:
    """返回命中的验证码输入框选择器（没有则 None）。"""
    for selector in _SELECTORS["captcha_input"]:
        try:
            if page.locator(selector).count() > 0:
                return selector
        except Exception:  # noqa: BLE001
            continue
    return None


def _solve_and_fill_captcha(
    page: Any,
    *,
    selector: str,
    captcha_solver: Callable[[Any], str] | None,
    click_timeout_ms: int,
    steps: dict[str, Any],
) -> bool:
    """处理一次人机挑战；成功返回 True。

    **先判形态再动手**（2026-12-14 改）：

    拼多多的人机校验是**双图缺口滑块**，没有输入框，要的是拖动。原来这里
    无条件走「识别文字 → 填输入框」，在滑块面前必然失败（`captcha_filled=False`
    然后被迫人工拖）。现在先探测滑块，有就拖，没有才退文字识别——两种形态
    都留着，平台灰度时不至于卡死。
    """
    if _solve_slider_challenge(page, steps=steps):
        steps["captcha_mode"] = "slider"
        return True
    # 不是滑块（或滑块没解开）→ 退回文字识别
    steps["captcha_mode"] = "text"
    solver = captcha_solver or (lambda p: default_captcha_solver(p))
    try:
        code = str(solver(page)).strip()
    except PddLoginError as exc:
        steps["hint"] = f"验证码自动识别失败：{exc}"
        return False
    except Exception as exc:  # noqa: BLE001 — OCR 服务异常也降级人工
        steps["hint"] = f"验证码识别异常（{type(exc).__name__}: {exc}），请手动输入"
        return False
    filled = _try_fill(page, (selector,), code, click_timeout_ms)
    steps["captcha_filled"] = bool(filled)
    steps["captcha_selector"] = filled or selector
    if not filled:
        steps["hint"] = "验证码输入框没找到，请手动输入验证码"
    return bool(filled)


def _apply_password_login(
    page: Any,
    *,
    account: str,
    password: str,
    captcha_solver: Callable[[Any], str] | None,
    click_timeout_ms: int = 8000,
    settle_ms: int = 2500,
) -> dict[str, Any]:
    """尽力自动完成「账号 + 密码 +（图形验证码）+ 登录」。

    实测（2026-12-01）拼多多登录页的验证码是**点登录之后**才出现的第二道挑战，
    所以顺序必须是「填账号密码 → 点登录 → 看有没有验证码 → 有就识别再点一次」，
    反过来（先找验证码再点登录）会永远看不到它。

    每一步单独 try：DOM 变了就停在那一步并给人工提示，外面继续轮询 ``PASS_ID``。
    """
    steps: dict[str, Any] = {
        "account_tab_clicked": False,
        "account_filled": False,
        "password_filled": False,
        "captcha_filled": False,
        "submit_clicked": False,
        "challenge_rounds": 0,
    }

    # **先切到「账号登录」tab**。
    # 拼多多登录页首屏默认是「扫码登录」，此时页面上根本没有账号/密码输入框，
    # 直接 _try_fill 会全部超时失败，最后只留下「账号或密码输入框没找到」
    # （2026-12-07 真机：自动化停在扫码页不动就是这个原因）。
    # 切换是 SPA 内的，点完要等一小会儿让表单渲染出来。
    tab_hit = _try_click(page, _SELECTORS["account_tab"], click_timeout_ms)
    steps["account_tab_clicked"] = bool(tab_hit)
    steps["account_tab_selector"] = tab_hit
    if tab_hit:
        time.sleep(0.9)
    else:
        # 没找到 tab 不代表一定在扫码页：有些灰度形态首屏就是账密表单，
        # 所以这里只记录不返回，交给下面的 _try_fill 判定。
        steps["account_tab_hint"] = "没找到「账号登录」tab，按首屏即表单继续尝试"

    steps["account_selector"] = _try_fill(page, _SELECTORS["account"], account, click_timeout_ms)
    steps["account_filled"] = bool(steps["account_selector"])
    steps["password_selector"] = _try_fill(page, _SELECTORS["password"], password, click_timeout_ms)
    steps["password_filled"] = bool(steps["password_selector"])

    if not steps["account_filled"] or not steps["password_filled"]:
        steps["hint"] = "账号或密码输入框没找到，请在浏览器里手动登录"
        return steps

    # 首屏若已经要求人机校验（少数灰度形态），先解决它再点登录。
    #
    # **触发条件不能只判「有没有验证码输入框」**（2026-12-14 修）：
    # 拼多多当前用的是双图缺口滑块，**没有输入框**。原来只调
    # ``_captcha_input_selector``，滑块形态下它返回 None，整段被跳过，
    # 于是「填完账密 → 点登录 → 静默失败 → 等人工」。
    #
    # 现在两种形态都算「有挑战」：有输入框，或者探测到滑块。
    pre = _captcha_input_selector(page)
    if pre or _find_slider_nodes(page) is not None:
        if not _solve_and_fill_captcha(
            page,
            selector=pre or "",
            captcha_solver=captcha_solver,
            click_timeout_ms=click_timeout_ms,
            steps=steps,
        ):
            return steps

    steps["submit_selector"] = _try_click(page, _SELECTORS["submit"], click_timeout_ms)
    steps["submit_clicked"] = bool(steps["submit_selector"])
    if not steps["submit_clicked"]:
        steps["hint"] = "没找到登录按钮，请手动点击登录"
        return steps

    # 点完登录再看是否弹出人机挑战（最多补两次，超过就交给人）
    for _ in range(2):
        try:
            page.wait_for_timeout(settle_ms)
        except Exception:  # noqa: BLE001 — 页面在跳转
            break
        selector = _captcha_input_selector(page)
        # 同上：滑块形态没有输入框，必须同时按滑块判一次
        has_slider = _find_slider_nodes(page) is not None
        if not selector and not has_slider:
            break
        steps["challenge_rounds"] = int(steps.get("challenge_rounds") or 0) + 1
        if not _solve_and_fill_captcha(
            page,
            selector=selector or "",
            captcha_solver=captcha_solver,
            click_timeout_ms=click_timeout_ms,
            steps=steps,
        ):
            return steps
        steps["submit_selector"] = _try_click(page, _SELECTORS["submit"], click_timeout_ms)
        steps["submit_clicked"] = bool(steps["submit_selector"])
    return steps


def _apply_qr_login(page: Any, *, click_timeout_ms: int = 6000) -> dict[str, Any]:
    """切到「扫码登录」并返回步骤摘要。

    扫码是**最省事的一档**：不用账号密码、不用图形验证码，用户用拼多多 App 扫一下
    就拿到 ``PASS_ID``。所以只要用户在场，默认优先推荐它（`pdd login --mode qr`）。
    """
    steps: dict[str, Any] = {"mode": "qr", "tab_clicked": False}
    hit = _try_click(page, _SELECTORS["qr_tab"], click_timeout_ms)
    steps["tab_clicked"] = bool(hit)
    steps["tab_selector"] = hit
    if not hit:
        steps["hint"] = "没找到「扫码登录」页签；页面可能已在扫码模式，直接扫码即可"
    return steps


def _apply_sms_verify(
    page: Any,
    *,
    code_provider: Callable[[], str] | None,
    click_timeout_ms: int = 8000,
) -> dict[str, Any]:
    """处理登录后的**短信二次验证**（手机号验证码）。

    拼多多在新设备/异地登录时会再要一次短信码（杰哥说的「手机号验证」）。
    这里只处理「页面上已经出现验证码输入框」的情况：
    点发送 → 取码 → 填 → 提交。取码来源由调用方注入（`common.sms` / `common.fnyunhao`），
    与抖店 `doudian/browser/phone_login.py` 用的是同一套公共接码。
    """
    steps: dict[str, Any] = {"sms_required": False, "code_filled": False}

    # 先给页面一点时间把短信验证框渲染出来。
    #
    # 调用方（``browser_login``）是在 ``_apply_password_login`` 刚点完登录后
    # 紧接着调本函数的，此时短信验证弹层往往还在动画/请求里，立刻找选择器
    # 会命中 0 个，函数直接返回 ``sms_required=False``，看起来像「没弹短信」，
    # 实际是查得太早。这里最多等 6 秒（12 × 500ms），出现了就往下走。
    selector = None
    for _ in range(12):
        for candidate in _SELECTORS["sms_code"]:
            try:
                if page.locator(candidate).count() > 0:
                    selector = candidate
                    break
            except Exception:  # noqa: BLE001
                continue
        if selector:
            break
        try:
            page.wait_for_timeout(500)
        except Exception:  # noqa: BLE001 — 页面跳走了就不用等了
            break
    if not selector:
        return steps

    steps["sms_required"] = True
    steps["code_selector"] = selector
    steps["send_selector"] = _try_click(page, _SELECTORS["sms_send"], click_timeout_ms)

    if code_provider is None:
        steps["hint"] = "需要短信验证码；未提供取码回调，请在浏览器里手动输入"
        return steps

    try:
        code = str(code_provider()).strip()
    except Exception as exc:  # noqa: BLE001 — 取码失败降级人工
        steps["hint"] = f"取码失败（{type(exc).__name__}: {exc}），请手动输入验证码"
        return steps

    filled = _try_fill(page, (selector,), code, click_timeout_ms)
    steps["code_filled"] = bool(filled)
    if not filled:
        steps["hint"] = "验证码已取到但没能填进输入框，请手动输入"
        return steps

    # 填完必须**立刻点提交**，否则验证码留在框里、页面不会往下走。
    # 2026-12-08 之前这里点不动的原因在 ``_try_click``：``text=登录`` 一次命中
    # 多个元素，Playwright strict 模式直接抛错，候选全挂后静默返回 None。
    steps["submit_selector"] = _try_click(page, _SELECTORS["submit"], click_timeout_ms)
    steps["submit_clicked"] = bool(steps["submit_selector"])

    # 点完给页面一点时间反应，再回读一次「验证码框还在不在」。
    # 还在 = 这次提交没被接受（码错了 / 按钮点到了别处），把情况记进 steps
    # 让上层日志能看出来，而不是干等 600 秒超时。
    if steps["submit_clicked"]:
        try:
            page.wait_for_timeout(1500)
            still_there = page.locator(selector).count() > 0
            steps["verified"] = not still_there
            if still_there:
                steps["hint"] = "已点提交，但验证码输入框仍在——可能码错或需重新获取"
        except Exception:  # noqa: BLE001 — 页面跳转/关闭都会抛，视为已提交
            steps["verified"] = True
    else:
        steps["hint"] = "验证码已填入，但没找到可点击的提交按钮，请在浏览器里手动点一下"
    return steps


def _apply_phone_login(
    page: Any,
    *,
    phone: str,
    code_provider: Callable[[], str] | None,
    click_timeout_ms: int = 8000,
) -> dict[str, Any]:
    """尽力自动完成「手机号 + 短信验证码」两步（部分账号/子账号有短信 tab）。"""
    steps: dict[str, Any] = {"phone_filled": False, "code_sent": False, "code_filled": False}

    # 先切到短信登录 tab（找不到就当作已经在短信表单上）
    _try_click(page, _SELECTORS["sms_tab"], click_timeout_ms=3000)

    steps["phone_selector"] = _try_fill(page, _SELECTORS["phone"], phone, click_timeout_ms)
    steps["phone_filled"] = bool(steps["phone_selector"])

    if not steps["phone_filled"]:
        steps["hint"] = "没找到手机号输入框，请手动完成登录"
        return steps

    steps["send_selector"] = _try_click(page, _SELECTORS["send_code"], click_timeout_ms)
    steps["code_sent"] = bool(steps["send_selector"])

    if code_provider is None:
        steps["hint"] = "已填手机号；未提供取码回调，请在浏览器里输入验证码完成登录"
        return steps

    try:
        code = str(code_provider()).strip()
    except Exception as exc:  # noqa: BLE001 — 取码失败降级为人工
        steps["hint"] = f"取码失败（{type(exc).__name__}: {exc}），请手动输入验证码"
        return steps

    steps["code_selector"] = _try_fill(page, _SELECTORS["code"], code, click_timeout_ms)
    steps["code_filled"] = bool(steps["code_selector"])
    steps["submit_selector"] = _try_click(page, _SELECTORS["submit"], click_timeout_ms)
    steps["submit_clicked"] = bool(steps["submit_selector"])
    return steps


def browser_login(
    *,
    cdp_url: str | None = None,
    session_path: str | Path | None = None,
    login_url: str | None = None,
    home_url: str | None = None,
    timeout_sec: float | None = None,
    poll_sec: float = 3.0,
    auto_launch: bool = True,
    navigate: bool = True,
    account: str | None = None,
    password: str | None = None,
    captcha_solver: Callable[[Any], str] | None = None,
    phone: str | None = None,
    code_provider: Callable[[], str] | None = None,
    mode: str = "auto",
    domain: str = DEFAULT_DOMAIN,
    api_base: str = DEFAULT_API_BASE,
    clear_stale_cookies: bool = False,
) -> dict[str, Any]:
    """在（新拉起的）Chrome 里完成登录，成功后把 Cookie 落成 Session。

    四种用法（``mode``）
    --------------------
    - ``qr``：点「扫码登录」页签，等用户用拼多多 App 扫。**最省事**，推荐。
    - ``password``：账号（可填手机号）+ 密码 → 点登录 → 若弹图形验证码则识别 →
      若再弹短信验证码，用 ``code_provider`` 取码补上（= 杰哥说的「手机号验证」）。
    - ``sms``：手机号 + 短信码（部分账号/子账号有短信 tab）。
    - ``auto``（默认）：有账号密码走 password；只给手机号走 sms；都没给就只开页面等人操作。

    任何一步 DOM 不匹配都降级为人工完成，不会让整条链路失败。

    :param clear_stale_cookies: **进页面之前先清掉浏览器里该域的 Cookie**。
        2026-12-08 踩到的坑：上架流程会先把磁盘 Session 里的 Cookie 注入浏览器
        （``_sync_cookies_to_browser``），注入的是**已经失效的 PASS_ID**。随后
        本函数进循环第 1 圈就 ``cookies_have_pass_id()`` 判真、直接存盘返回，
        账密登录那段代码根本没机会跑；``ensure_login`` 再探针才发现「会话已过期」，
        整条链路 1 秒内失败，日志里看起来像「自动刷新也失败了」。

        强制重登（``force=True``）时必须传 ``True``，先把陈旧 Cookie 清干净，
        循环里才不会误判成「已登录」。

    :param captcha_solver: 入参是 playwright ``page``，返回图形验证码字符串；
        默认用 ``default_captcha_solver``（截图 + 云码 ``common.jfby​m``）。
    :param code_provider: 无参回调，返回短信验证码字符串
        （通常包 ``common.sms.wait_sms_code`` / ``common.fnyunhao.wait_sms_code``）。
    :return: 摘要（``session`` / ``cookie_count`` / ``token_present`` / ``final_url`` / ``auto``）
    """
    cdp = resolve_cdp_url(cdp_url)
    if not cdp:
        raise PddLoginError("未设置 CDP。\n" + _format_cdp_help())

    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    target_url = resolve_login_url(login_url)

    # 超时：显式参数 → PDD_LOGIN_TIMEOUT_SEC → 600s（人工接码/输验证码的常态上限）
    if timeout_sec is None:
        raw = (os.getenv("PDD_LOGIN_TIMEOUT_SEC") or "").strip()
        timeout_sec = float(raw) if raw else 600.0

    try:
        # 拼多多必须用自己的 profile（.chrome_profiles/<账号>），不能挂日常 User Data：
        # 新版 Chrome 对默认 User Data 目录**禁用远程调试端口**，拉起后 9222 永远连不上，
        # 表现就是「45s 内无法访问 CDP」。AGENTS.md 把拼多多多账号 profile 列为
        # 「暂留例外」——一个账号一套目录，两个店铺不能共用同一份 Cookie。
        from .session.store import normalize_alias

        target_profile = Path(".chrome_profiles") / normalize_alias(account or "default")

        # ── 先清场：关掉占着 CDP 端口的其它 Chrome ────────────────────
        #
        # 端口只有一个。9222 上通常已经挂着 ``.chrome_automation_profile``
        # 那个 Chrome（其它流程用的），此时 ``ensure_chrome_cdp`` 起不来新的，
        # 只会**附着到已有进程**——于是「想要 A 的 profile，实际用的是 B」，
        # 两个店铺的登录态互相污染（2026-12-08 杰哥要求启动前清场）。
        #
        # ``keep_user_data_dir`` 传本账号的 profile 目录：万一占着的那个
        # **正好就是**要用的 profile，就不关（省一次冷启动）。
        # 需要保留现场调试时设 ``PDD_LOGIN_KILL_CDP_CHROME=0`` 关掉清场。
        if (os.getenv("PDD_LOGIN_KILL_CDP_CHROME") or "1").strip() not in ("0", "false", "no", "off"):
            try:
                from common.browser.launch import close_chrome_on_cdp_port

                swept = close_chrome_on_cdp_port(cdp, keep_user_data_dir=target_profile)
                logger.info(
                    "步骤:CDP 清场 closed=%s kept=%s port=%s",
                    swept.get("closed"), swept.get("kept"), swept.get("port"),
                )
                if swept.get("closed"):
                    print(
                        f"[pdd.login] 已关闭占用 {swept['port']} 端口的 Chrome: "
                        f"{swept['closed']}（为 {target_profile.name} 的 profile 让位）"
                    )
                elif swept.get("kept"):
                    print(
                        f"[pdd.login] 端口 {swept['port']} 上已有同 profile 的 Chrome"
                        f"（pid={swept['kept']}），直接复用"
                    )
            except Exception as exc:  # noqa: BLE001 — 清场失败就让 ensure_chrome_cdp 自己处理
                print(f"[pdd.login] 清场失败（继续尝试拉起）: {type(exc).__name__}: {exc}")

        logger.info("步骤:拉起/附着 Chrome profile=%s cdp=%s", target_profile, cdp)
        chrome = ensure_chrome_cdp(
            cdp,
            auto_launch=auto_launch,
            prefer_default_profile=False,
            user_data_dir=str(target_profile),
        )
    except ChromeLaunchError as exc:
        raise PddLoginError(str(exc)) from exc

    summary: dict[str, Any] = {
        "ok": False,
        "cdp_url": cdp,
        "chrome": chrome,
        "login_url": target_url,
        "account": account or None,
        "phone": phone or None,
        "auto": {},
    }

    pw, browser, page = _connect(cdp, navigate_url=target_url if navigate else None)

    # 清掉陈旧 Cookie（只在强制重登时做，见 docstring 的 clear_stale_cookies）。
    #
    # 为什么必须清：``cookies_have_pass_id`` 只判断「有没有 PASS_ID」这个键，
    # 判断不了它是否还有效。注入进来的旧 PASS_ID 会让循环第 1 圈就误判成
    # 「已登录」，账密/短信登录整段被跳过，最后在 ensure_login 的探针那里
    # 才暴露「会话已过期」——现场表现就是「自动刷新也失败了」。
    #
    # 清完要重新导航到登录页：清 Cookie 会让当前页面变成未登录态，
    # 部分前端状态（比如已点开的扫码页签）不会自己刷新。
    if clear_stale_cookies:
        cleared = 0
        try:
            for ctx in browser.contexts:
                try:
                    cleared += len(ctx.cookies())
                    ctx.clear_cookies()
                except Exception:  # noqa: BLE001 — 某个 context 异常不影响其它
                    continue
        except Exception:  # noqa: BLE001 — 整体失败就按原样继续
            pass
        if cleared:
            print(f"[pdd.login] 已清除 {cleared} 个陈旧 Cookie，重新打开登录页")
        if navigate:
            try:
                page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            except Exception:  # noqa: BLE001 — 导航失败也让循环自己轮询
                pass

    deadline = time.time() + max(1.0, float(timeout_sec))
    last_url = ""
    last_n = 0
    auto_done = False
    try:
        while True:
            cookies = _collect_cookies(browser)
            last_n = len(cookies)
            try:
                last_url = page.url or ""
            except Exception:  # noqa: BLE001 — 页面关掉时读 URL 会抛
                last_url = ""

            # 已经登录：把 Cookie 存成 Session 就收工。
            # 判定只看 PASS_ID 是否存在——**不看**当前 URL：拼多多在已登录状态下
            # 也会把 /login/ 这类地址留在地址栏（甚至就是我们把页面开在登录页），
            # 之前用「URL 不在登录页」当条件，会导致有 Cookie 也一直等到超时。
            if cookies_have_pass_id(cookies):
                payload = _sync_payload(
                    cookies, session_path=path, domain=domain, api_base=api_base
                )
                summary.update(
                    {
                        "ok": True,
                        "session": str(path),
                        "final_url": last_url,
                        "cookie_count": len(payload.get("cookies") or []),
                        "token_present": bool(payload.get("token")),
                    }
                )
                return summary

            # 自动填表只做一次：避免每次轮询都重复点击（发送验证码会触发频控，
            # 重复提交账号密码也可能触发风控）
            if not auto_done and (mode != "qr" or phone or account):
                if mode == "qr":
                    summary["auto"] = _apply_qr_login(page)
                elif account and password:
                    summary["auto"] = _apply_password_login(
                        page,
                        account=account,
                        password=password,
                        captcha_solver=captcha_solver,
                    )
                    # 二次验证：账号登录后若弹短信码，用公共接码补上
                    sms = _apply_sms_verify(page, code_provider=code_provider)
                    if sms.get("sms_required"):
                        summary.setdefault("auto", {})["sms_verify"] = sms
                elif phone:
                    summary["auto"] = _apply_phone_login(
                        page, phone=phone, code_provider=code_provider
                    )
                auto_done = True

            if time.time() >= deadline:
                raise PddLoginError(
                    "等待登录超时：浏览器里仍没有 PASS_ID，或页面还停在登录页。"
                    "请在已打开的浏览器窗口里完成登录（账号密码+验证码 / 扫码）后重试。"
                    f" last_url={last_url!r} cookies={last_n}"
                )
            time.sleep(max(0.5, float(poll_sec)))
    finally:
        # 只断开 CDP 连接，不要 close browser（那是用户的日常 Chrome，关掉会丢上下文）
        try:
            pw.stop()
        except Exception:  # noqa: BLE001
            pass


def _sync_payload(
    cookies: list[dict[str, Any]],
    *,
    session_path: Path,
    domain: str,
    api_base: str,
) -> dict[str, Any]:
    """把浏览器 Cookie 转成 Session payload 并落盘（失败转成本模块异常）。"""
    try:
        payload = cookies_to_session_payload(cookies, domain=domain, api_base=api_base)
    except SessionImportError as exc:
        raise PddLoginError(str(exc)) from exc
    write_session_payload(payload, session_path)
    return payload


# ────────────────────────────────────────────────────────── 统一入口


def ensure_login(
    *,
    session_path: str | Path | None = None,
    cdp_url: str | None = None,
    force: bool = False,
    account: str | None = None,
    password: str | None = None,
    captcha_solver: Callable[[Any], str] | None = None,
    phone: str | None = None,
    code_provider: Callable[[], str] | None = None,
    mode: str = "auto",
    auto_launch: bool = True,
    timeout_sec: float | None = None,
    poll_sec: float = 3.0,
) -> dict[str, Any]:
    """保证「有一个可用的 Session」：先探针，必要才登录。

    这是 pipeline 与 CLI 的默认入口——批量场景下每发一个商品都调它，已经登录
    时只多一次只读请求，代价极小。

    账号密码默认取环境变量 ``PDD_LOGIN_ACCOUNT`` / ``PDD_LOGIN_PASSWORD``，
    手机号取 ``PDD_LOGIN_PHONE``；都不给就退化成「开浏览器等人登录」。

    :param force: True 时跳过探针直接走浏览器登录（换账号/怀疑 Cookie 被写坏时用）
    """
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH

    if not force and path.is_file():
        # 同 probe_session：探针用 auto_persist=False，别让失败的探针把文件写空
        client = PddClient(auto_persist=False)
        try:
            client.load_session(path)
        except (OSError, ValueError, FileNotFoundError) as exc:
            probe = {"ok": False, "expired": True, "reason": f"session 读取失败: {exc}"}
        else:
            probe = probe_session(client)
        if probe.get("ok"):
            return {
                "ok": True,
                "mode": "reuse",
                "session": str(path),
                "cookie_count": len(list(client.session.cookies)),
                "token_present": bool(client.token),
                "probe": probe,
            }
        if probe.get("expired") is False:
            # 网络抖动等非鉴权错误：不贸然重登，把原因抛给调用方决定
            raise PddLoginError(
                "会话探针失败但不像登录过期（可能是网络/接口异常）："
                f"{probe.get('reason')}"
            )

    login = browser_login(
        cdp_url=cdp_url,
        session_path=path,
        account=account or (os.getenv("PDD_LOGIN_ACCOUNT") or "").strip() or None,
        password=password or (os.getenv("PDD_LOGIN_PASSWORD") or "").strip() or None,
        captcha_solver=captcha_solver,
        phone=phone or (os.getenv("PDD_LOGIN_PHONE") or "").strip() or None,
        code_provider=code_provider,
        mode=mode,
        auto_launch=auto_launch,
        timeout_sec=timeout_sec,
        poll_sec=poll_sec,
        # 只有「强制重登」才清 Cookie。
        #
        # 走到这一行说明上一段探针已经失败（或调用方 force=True 直接跳过探针），
        # 也就是浏览器里那份 PASS_ID 一定是坏的/过期的。不清掉它，
        # ``browser_login`` 的循环第一圈就会 ``cookies_have_pass_id()`` 判真、
        # 立刻返回，账密登录根本没机会执行——2026-12-08 的
        # 「自动刷新也失败了：登录后探针仍失败」就是这么来的。
        #
        # 非强制路径（force=False 且探针成功）在上面就 return 了，不会到这里，
        # 所以正常的「复用登录态」不受影响，不会每次跑任务都清一遍 Cookie。
        clear_stale_cookies=True,
    )

    # 登录拿到 Cookie 后再探一次：确认服务端真的认这组 Cookie
    # （影刀流程里「登录成功但 PASS_ID 被编码改坏」就属于这种情况）
    client = PddClient(auto_persist=False)
    try:
        client.load_session(path)
    except (OSError, ValueError, FileNotFoundError) as exc:
        raise PddLoginError(f"登录后 Session 写入异常: {exc}") from exc
    probe = probe_session(client)
    if not probe.get("ok"):
        raise PddLoginError(f"登录后探针仍失败: {probe.get('reason')}")

    login.update({"mode": "browser-login", "probe": probe})
    return login


def login_with_cookie(
    header: str,
    *,
    session_path: str | Path | None = None,
) -> dict[str, Any]:
    """手工 Cookie 头导入 + 立即探针（给「不想开浏览器」的场景留的口子）。"""
    path = Path(session_path) if session_path is not None else DEFAULT_SESSION_PATH
    try:
        _, payload = import_cookie_header(header, session_path=path)
    except SessionImportError as exc:
        raise PddLoginError(str(exc)) from exc

    client = PddClient(auto_persist=False)
    client.load_session(path)
    probe = probe_session(client)
    if not probe.get("ok"):
        raise PddLoginError(f"Cookie 已写入但探针失败: {probe.get('reason')}")
    return {
        "ok": True,
        "mode": "cookie",
        "session": str(path),
        "cookie_count": len(payload.get("cookies") or []),
        "token_present": bool(payload.get("token")),
        "probe": probe,
    }
