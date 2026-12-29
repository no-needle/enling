"""千牛登录只检测验证状态。出现挑战时暂停，由操作员在原浏览器完成。"""

import os  # 读取登录后等待验证弹窗出现的时限。
import time  # 用单调时钟避免系统时间调整影响等待期限。
from typing import Any  # 浏览器页面也可用离线测试替身。

from taskhub_core.runlog import get_logger

DRAG_SEL = (
    "#nc_1_n1z, "
    ".btn_slide, "
    ".nc_iconfont.btn_slide, "
    "#nc_1_n1z .nc_iconfont, "
    "[class*='slider-btn'], "
    "[class*='slide-btn']"
)

# 登录弹窗可能显示在独立框架内。
PUZZLE_SEL = (
    "#baxia-dialog-content, "
    ".baxia-dialog-content, "
    "iframe[src*='punish'], "
    "#tcaptcha_iframe, "
    "#tcaptcha_iframe_dy, "
    "iframe[src*='turing.captcha']"
)

CAPTCHA_TEXTS = (
    "请完成验证",
    "拖动滑块",
    "点击按钮开始验证",
    "请按住滑块",
    "向右拖动",
    "向右滑动验证",
    "拖动完成上方拼图",
)

# 保留旧文案常量，供页面状态检测和兼容调用。
PURE_NC_TEXTS = (
    "向右滑动验证",
    "请按住滑块，拖动到最右边",
    "请按住滑块拖动到最右边",
)

# 阿里 NC 通过后手柄常仍在 DOM，必须靠文案/样式判定，否则会误当成未过码。
PASS_TEXTS = (
    "验证通过",
    "验证成功",
    "通过验证",
)


class TmallSliderError(RuntimeError):
    """验证未完成时阻止后续登录操作。"""


def _scope_has_text(page: Any, texts: tuple[str, ...]) -> bool:
    """主文档 / 登录 iframe 内是否可见任一文案。"""
    for scope in _scopes(page):
        for text in texts:
            try:
                if scope.get_by_text(text, exact=False).first.is_visible():
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


def _nc_already_passed(page: Any) -> bool:
    """阿里 NC 是否已显示通过（手柄可能仍可见）。"""
    if _scope_has_text(page, PASS_TEXTS):
        return True
    for scope in _scopes(page):
        for sel in (
            "#nc_1_n1z.btn_ok",
            ".btn_ok.nc_iconfont",
            ".nc_iconfont.btn_ok",
            "#nc_1_n1z[class*='btn_ok']",
        ):
            try:
                if scope.locator(sel).first.is_visible():
                    return True
            except Exception:  # noqa: BLE001
                continue
    return False


def captcha_actionable(page: Any) -> bool:
    """是否出现**必须处理**的滑块/拼图（可选人机：没有则不应阻塞登录）。

    判定（任一即可）：可见拖动手柄、腾讯/处罚 iframe、明确拖动文案。
    不把单独的 ``#nocaptcha`` / ``[class*=baxia]`` 当命中——登录页常驻易误检。
    已显示「验证通过」时返回 False，避免通过后手柄仍在导致死循环。
    """
    if _nc_already_passed(page):
        return False
    if _tencent_iframe_visible(page):
        return True
    if _pick_drag(page) is not None:
        return True
    scopes = _scopes(page)
    for scope in scopes:
        try:
            if scope.locator(PUZZLE_SEL).first.is_visible():
                return True
        except Exception:  # noqa: BLE001
            pass
    return _scope_has_text(page, CAPTCHA_TEXTS)


# 兼容旧名：成功判定 / 拖后是否消失也走「可操作」语义。
captcha_hint_visible = captcha_actionable


def _scopes(page: Any) -> list[Any]:
    """主文档优先；登录框在 ``#alibaba-login-box`` 时追加 frame_locator。"""
    out: list[Any] = [page]
    try:
        frame = page.locator("#alibaba-login-box").first
        if frame.is_visible():
            out.append(page.frame_locator("#alibaba-login-box"))
    except Exception:  # noqa: BLE001
        pass
    return out


def _tencent_iframe_visible(page: Any) -> bool:
    for sel in ("#tcaptcha_iframe_dy", "#tcaptcha_iframe", "iframe[src*='turing.captcha']"):
        try:
            if page.locator(sel).first.is_visible():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _find_visible(scope: Any, selector: str) -> Any | None:
    try:
        loc = scope.locator(selector).first
        if loc.is_visible():
            return loc
    except Exception:  # noqa: BLE001
        return None
    return None


def _pick_drag(page: Any) -> Any | None:
    for scope in _scopes(page):
        hit = _find_visible(scope, DRAG_SEL)
        if hit is not None:
            return hit
    return None


def solve_ali_slider_with_jfbym(page: Any, *, client: Any = None, retry: int | None = None) -> bool:
    """兼容旧入口，明确拒绝自动处理，不向外部发送页面内容。"""
    return False


def solve_tencent_branch(page: Any) -> bool:
    """兼容旧入口，返回未通过，交由操作人验证。"""
    return False


def ensure_login_no_captcha(
    page: Any,
    *,
    stage: str = "",
    wait_appear_sec: float | None = None,
) -> None:
    """短暂等待延迟弹窗，命中后暂停，不能把等待结束当成验证成功。"""
    log = get_logger("tmall.browser.slider_captcha")
    label = (stage or "千牛登录").strip()
    if wait_appear_sec is None:
        wait_appear_sec = float(os.getenv("TMALL_SLIDER_WAIT_SEC", "2") or "2")
    deadline = time.monotonic() + max(0.0, float(wait_appear_sec))
    hit = False
    # 至少查一次：wait=0（单测）时也能发现已弹出的码。
    while True:
        if captcha_actionable(page):
            hit = True
            break
        if time.monotonic() >= deadline:
            break
        try:
            page.wait_for_timeout(350)
        except Exception:  # noqa: BLE001
            time.sleep(0.35)
    if not hit:
        log.info("步骤:%s 未出现可操作滑块（非必现），继续", label)
        return

    raise TmallSliderError(f"{label}：请在当前浏览器人工完成验证后重试")
