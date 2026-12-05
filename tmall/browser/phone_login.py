# -*- coding: utf-8 -*-
"""千牛短信登录。以工作台路径和登录表单是否消失判定结果。

对齐设计 ``2026-12-05-tmall-phone-login-design``：手机号 + **仅 MySQL** 接码
（``common.sms.wait_sms_code``）；**不**走蜂鸟云号 ``ensure_token`` / 换票，
也**不**走抖店 ``wait_login_sms_code`` 的 ``fnyunhao`` 支路。
成功标准为进入千牛工作台（URL 含 ``QnworkbenchHome``），不做密码登录。
"""

# datetime / timedelta：点发送后的 sent_at；mysql 窗 = sent_at−1min（对齐抖店）。
from datetime import datetime, timedelta

# time.monotonic：页面总超时用单调时钟，不受系统改时影响。
from time import monotonic

# urlsplit：分开校验域名和路径，避免把登录跳转参数误判为首页。
from urllib.parse import urlsplit

# typing：Playwright page / 可选注入。
from typing import Any, Callable

# Playwright 超时异常转为可读错误，避免把带账号的浏览器详情打出去。
from playwright.sync_api import Error

# common.sms：与抖店登录 mysql 支路同一公共接码入口（wait_sms_code）。
from common.sms import SmsCodeError
from common.sms import wait_sms_code as poll_sms_code

# common.runlog：步骤日志（CLI 点测也能在控制台看到卡在哪一步）。
from common.runlog import get_logger

LOGIN_URL = "https://myseller.taobao.com/home.htm/QnworkbenchHome/"
FRAME = "#alibaba-login-box"
# 只用短信表单专属 name，禁止 placeholder*='手机'：密码登录账号框常写
# 「账号名/邮箱/手机号」，会被误判已在短信态，导致从不点「短信登录」。
PHONE = "input[name=fm-sms-login-id], #fm-sms-login-id"
# 千牛短信框实测为 fm-smscode；保留 checkcode 别名以防旧版页面。
CODE = (
    "input[name=fm-smscode], #fm-smscode, "
    "input[name=fm-sms-login-checkcode], #fm-sms-login-checkcode, "
    "input[placeholder*='验证码']"
)
# 影刀「密码登录」对侧：密码态下切到短信的 tab（class 对齐 login-switch-tab）。
SMS_TAB = (
    "a.sms-login-tab-item, "
    ".login-switch-tab a.sms-login-tab-item, "
    "a[class*='sms-login']"
)
SEND_CODE = "获取验证码"
# 实测按钮 class：fm-button fm-submit sms-login；role 文案「登录」作兜底。
LOGIN_BTN = (
    "button.fm-button.fm-submit.sms-login, "
    "button.fm-button.fm-submit, "
    "button.sms-login, "
    "button.fm-submit"
)


class BrowserLoginError(RuntimeError):
    """登录步骤无法完成。"""


def _form(page: Any) -> Any:
    # 影刀记录的表单位于登录 iframe；页面直接渲染表单时用主文档。
    if page.locator(FRAME).first.is_visible():
        return page.frame_locator(FRAME)
    return page


def login_form_visible(page: Any) -> bool:
    return page.locator(FRAME).first.is_visible() or page.locator(
        "input[name=fm-login-id], " + PHONE
    ).first.is_visible()


def _visible(scope: Any, selector: str) -> bool:
    try:
        return bool(scope.locator(selector).first.is_visible())
    except Exception:  # noqa: BLE001
        return False


def _sms_ready(form: Any) -> bool:
    """短信态就绪：短信手机框可见，或已露出「获取验证码」。"""
    if _visible(form, PHONE):
        return True
    try:
        return bool(form.get_by_text(SEND_CODE, exact=True).first.is_visible())
    except Exception:  # noqa: BLE001
        return False


def _click_sms_tab(form: Any, *, timeout_ms: int) -> bool:
    """点短信 Tab：先稳定 class，再文案「短信登录」。"""
    if _visible(form, SMS_TAB):
        try:
            form.locator(SMS_TAB).first.click(timeout=timeout_ms)
            return True
        except Exception:  # noqa: BLE001
            pass
    try:
        loc = form.get_by_text("短信登录", exact=True).first
        if loc.is_visible():
            loc.click(timeout=timeout_ms)
            return True
    except Exception:  # noqa: BLE001
        pass
    # 个别构建文案略有差异
    for text in ("短信验证登录", "手机短信登录"):
        try:
            loc = form.get_by_text(text, exact=False).first
            if loc.is_visible():
                loc.click(timeout=timeout_ms)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _switch_to_sms_tab(page: Any, *, deadline: float) -> Any:
    """多轮切到短信登录，直到 ``fm-sms-login-id`` / 获取验证码可见。

    知识点：千牛默认常落在扫码或密码态；影刀 ``password-login-tab-item`` 证明
    短信态与密码态靠 ``login-switch-tab`` 互切。必须等短信专属控件出现再填号。
    """
    last_err = "未切入短信登录"
    while monotonic() < deadline:
        form = _form(page)
        if _sms_ready(form):
            return form
        clicked = _click_sms_tab(
            form, timeout_ms=max(1, int((deadline - monotonic()) * 1000))
        )
        if clicked:
            page.wait_for_timeout(500)
            form = _form(page)
            if _sms_ready(form):
                return form
            last_err = "已点短信登录但仍未出现手机号框"
        else:
            last_err = "未找到短信登录入口"
            page.wait_for_timeout(300)
    raise BrowserLoginError(last_err)


def on_qianniu_homepage(page: Any) -> bool:
    """是否已在千牛工作台首页。

    计划约定：URL **包含** ``QnworkbenchHome``（不要求 path 精确相等），
    且登录表单不可见，避免登录后落到带尾缀/index 的路径被误判失败。
    """
    address = urlsplit(page.url or "")
    host = (address.hostname or "").lower()
    path = address.path or ""
    if host != "myseller.taobao.com" and not host.endswith(".myseller.taobao.com"):
        return False
    if "QnworkbenchHome" not in path:
        return False
    return not login_form_visible(page)


def _wait_for(page: Any, condition: Callable[[Any], bool], deadline: float, message: str) -> None:
    while not condition(page):
        if monotonic() >= deadline:
            raise BrowserLoginError(message)
        page.wait_for_timeout(200)


def _maybe_handle_slider(page: Any, *, stage: str) -> None:
    """发码 / 登录后短等人机；云码优先，失败则防风控阻塞等人（对齐上架侧）。

    自动过码失败且控件仍在时：``wait_for_human_slider_unblock``，不立刻抛错狂重试。
    """
    # 延迟导入：避免顶层拉起 opencv/jfbym；单测可 monkeypatch 本函数或模块入口。
    from tmall.anti_risk import wait_for_human_slider_unblock

    from .slider_captcha import (
        TmallSliderError,
        captcha_actionable,
        ensure_login_no_captcha,
    )

    try:
        ensure_login_no_captcha(page, stage=stage)
        return
    except TmallSliderError as exc:
        reason = str(exc) or "千牛登录人机验证自动处理失败"
    except BrowserLoginError:
        raise
    except Exception as exc:  # noqa: BLE001
        reason = f"千牛登录人机自动处理异常: {type(exc).__name__}"

    if not captcha_actionable(page):
        return
    wait_for_human_slider_unblock(reason=f"{stage}: {reason}", page=page)
    if captcha_actionable(page):
        raise BrowserLoginError(
            f"{stage}: 滑块仍在，人工处理后请确认验证已通过再重试"
        )


def _mysql_sms_window(sent_at: datetime) -> tuple[datetime, datetime]:
    """计算 mysql 接码时间窗 ``(since, not_before)``。

    与抖店 **mysql** 支路同形（宽查 1 分钟 + not_before），并修两处实测坑：
    1. 表 ``created_at`` 多为秒级；``datetime.now()`` 带微秒时，同秒入库会
       ``created_at >= not_before`` 失败（探针：``.847`` 滤掉 ``.000``）。
    2. 本机/入库时钟差数秒：``not_before`` 再减 5 秒容差（不引入蜂鸟换票流程）。
    """
    anchor = sent_at.replace(microsecond=0)
    since = anchor - timedelta(minutes=1)
    not_before = anchor - timedelta(seconds=5)
    return since, not_before


def _click_login_button(form: Any, *, timeout_ms: int) -> None:
    """点击短信登录提交按钮；优先稳定 class，再文案 role。"""
    if _visible(form, LOGIN_BTN):
        form.locator(LOGIN_BTN).first.click(timeout=timeout_ms)
        return
    form.get_by_role("button", name="登录", exact=True).first.click(timeout=timeout_ms)


def _wait_login_sms_mysql(
    phone: str,
    *,
    sent_at: datetime,
    wait_sms_code: Callable[..., str],
) -> str:
    """登录接码：只调公共 ``common.sms.wait_sms_code``（MySQL），无蜂鸟换票。

    attempts/interval 走 SMS_* 默认（与抖店 mysql 筛选口径一致）。
    """
    log = get_logger("tmall.browser.phone_login")
    since, not_before = _mysql_sms_window(sent_at)
    log.info(
        "步骤:开始 MySQL 接码 since=%s not_before=%s",
        since.strftime("%Y-%m-%d %H:%M:%S"),
        not_before.strftime("%Y-%m-%d %H:%M:%S"),
    )
    try:
        code = wait_sms_code(
            phone,
            since=since,
            not_before=not_before,
        )
    except SmsCodeError as exc:
        raise BrowserLoginError(f"查询千牛登录短信失败：{exc}") from None
    except Exception:
        raise BrowserLoginError("查询千牛登录短信失败，请检查 MySQL 接码配置") from None
    code = (code or "").strip()
    if code:
        log.info("步骤:MySQL 接码成功 code_len=%s", len(code))
        return code
    raise BrowserLoginError(
        "未收到千牛登录短信。请核对 MYSQL_* 与 sms_verification_code 转发逻辑。"
    )


def ensure_phone_sms_login(
    page: Any,
    *,
    phone: str,
    wait_sms_code: Callable[..., str] = poll_sms_code,
    timeout_sec: float = 120,
) -> dict[str, Any]:
    """发码后按手机号查询本轮短信，提交并等待进入工作台。"""
    log = get_logger("tmall.browser.phone_login")
    phone = (phone or "").strip()
    if not phone:
        raise BrowserLoginError("缺少天猫登录手机号")
    if on_qianniu_homepage(page):
        return {"ok": True, "already_logged_in": True}
    deadline = monotonic() + float(timeout_sec)

    def remaining_ms() -> int:
        return max(1, int((deadline - monotonic()) * 1000))

    # 单步操作封顶，避免 remaining 近 10 分钟时 fill/click 空等挂死。
    def action_ms(cap: int = 15_000) -> int:
        return max(1, min(int(cap), remaining_ms()))

    try:
        try:
            page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        log.info("步骤:等待千牛登录表单")
        _wait_for(page, login_form_visible, deadline, "千牛登录表单加载超时")
        form = _switch_to_sms_tab(page, deadline=deadline)
        log.info("步骤:已切入短信登录，填写手机号")
        form.locator(PHONE).first.fill(phone, timeout=action_ms())
        # 与抖店一致：先点发送，再记 sent_at；无滑块时也短等，降低同秒入库竞态。
        form.get_by_text(SEND_CODE, exact=True).first.click(timeout=action_ms())
        sent_at = datetime.now()
        log.info("步骤:已点获取验证码 sent_at=%s", sent_at.strftime("%Y-%m-%d %H:%M:%S"))
        _maybe_handle_slider(page, stage="千牛登录发送验证码")
        try:
            page.wait_for_timeout(2_000)
        except Exception:  # noqa: BLE001
            pass
        code = _wait_login_sms_mysql(
            phone, sent_at=sent_at, wait_sms_code=wait_sms_code,
        )
        # 发码/滑块后 iframe 可能重建，必须重新取 form 再填码。
        form = _form(page)
        if not _sms_ready(form):
            form = _switch_to_sms_tab(page, deadline=deadline)
        log.info("步骤:填写短信验证码")
        form.locator(CODE).first.fill(code, timeout=action_ms())
        try:
            page.wait_for_timeout(400)
        except Exception:  # noqa: BLE001
            pass
        _click_login_button(form, timeout_ms=action_ms())
        log.info("步骤:已点击登录按钮")
        # 提交登录后也可能再弹人机，与发码后同样走云码门。
        _maybe_handle_slider(page, stage="千牛登录提交")
        log.info("步骤:等待进入千牛工作台")
        _wait_for(page, on_qianniu_homepage, deadline, "登录后未进入千牛工作台")
    except BrowserLoginError:
        raise
    except Error as exc:
        # 保留 Playwright 原文便于点测排障（超时选择器等），勿带账号明文以外的隐私。
        raise BrowserLoginError(
            f"千牛登录表单操作失败：{exc}"
        ) from None
    return {"ok": True, "already_logged_in": False}
