"""抖店只检测验证提示，按配置等待人工完成或明确中止。"""

from __future__ import annotations

# os：读等待开关与超时。
import os

# sys：stderr 提示人工。
import sys

# time：轮询 sleep。
import time

# typing：可选 Playwright page。
from typing import Any

from taskhub_core.runlog import get_logger

# 文案 / URL 启发式（接口 msg、页面 URL、可见文案）
_CAPTCHA_HINTS = (
    "滑块",
    "验证码",
    "人机验证",
    "安全验证",
    "请完成验证",
    "点击按钮开始验证",
    "captcha",
    "verify.snssdk",
    "verify.zijieapi",
    "baxia-dialog",
    "baxia_captcha",
    "/captcha/",
)

# 页面内常见验证容器（可见即视为待人工）
# 注意：登录表单「发送验证码」按钮 class 含 captcha（account-center-code-captcha），
# 输入框 placeholder 也有「验证码」——必须排除，否则会误判成滑块一直等人。
_PAGE_DETECT_JS = """
() => {
  const hints = [
    '请完成下列验证', '请完成下列验证后继续', '人机验证', '安全验证',
    '请完成验证', '点击按钮开始验证', '拖动滑块',
    '拖动完成上方拼图', '按住左边按钮拖动'
  ];
  const sel = [
    '#captcha_container', '#captcha-verify', '#vc_captcha_box',
    '#ecomLoginForm-slide-container', '.captcha-disable-scroll',
    '.vc-captcha-verify', 'iframe[src*="captcha"]',
    'iframe[src*="verify"]', '[class*="baxia"]', '#baxia-dialog-content',
    '[class*="captcha_verify"]', '[class*="captcha-verify"]',
    '[class*="CaptchaVerify"]'
  ];
  const isLoginSmsWidget = (n) => {
    if (!n || !n.className) return false;
    const cls = String(n.className);
    if (cls.includes('account-center-code-captcha')) return true;
    if (cls.includes('account-center-fetch-code')) return true;
    const id = String(n.id || '');
    if (id.includes('account-center-code-input')) return true;
    const name = String(n.getAttribute && n.getAttribute('name') || '');
    if (name === 'mobilecaptcha' || name === 'mobile') return true;
    return false;
  };
  const visible = (n) => {
    const st = window.getComputedStyle(n);
    return !!(st && st.display !== 'none' && st.visibility !== 'hidden'
      && n.offsetParent !== null);
  };
  for (const s of sel) {
    const nodes = document.querySelectorAll(s);
    for (const n of nodes) {
      if (isLoginSmsWidget(n)) continue;
      if (visible(n)) return {hit: true, via: 'selector:' + s};
    }
  }
  // 宽匹配 class/id 含 captcha，但跳过短信发送钮
  for (const n of document.querySelectorAll('[class*="captcha"], [id*="captcha"]')) {
    if (isLoginSmsWidget(n)) continue;
    if (visible(n)) return {hit: true, via: 'selector:captcha-like'};
  }
  const body = (document.body && document.body.innerText) || '';
  for (const h of hints) {
    if (body.includes(h)) return {hit: true, via: 'text:' + h};
  }
  return {hit: false, via: ''};
}
"""


class CaptchaWaitTimeout(Exception):
    """等待人工完成验证超时。"""


class CaptchaDetected(Exception):
    """检测到验证码且未开启等待（或等待被关闭）。"""


def _env_bool(name: str, default: bool = True) -> bool:
    raw = (os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def looks_like_captcha_text(*parts: Any) -> bool:
    """任意片段是否像滑块/图形验证提示。"""
    blob = " ".join(str(p or "") for p in parts).lower()
    if not blob.strip():
        return False
    for h in _CAPTCHA_HINTS:
        if h.lower() in blob:
            return True
    return False


def page_shows_captcha(page: Any) -> tuple[bool, str]:
    """用页内 JS 判断是否仍有验证码 UI。返回 (是否存在, 原因)。

    主页面 + 各 iframe 都查一遍：抖店登录滑块经常挂在 verify iframe 里，
    只 ``page.evaluate`` 主文档会漏检，导致遗漏人工提示。
    """
    if page is None:
        return False, ""
    contexts: list[Any] = [page]
    try:
        for frame in list(getattr(page, "frames", []) or []):
            if frame is not None and frame is not page:
                contexts.append(frame)
    except Exception:  # noqa: BLE001
        pass
    for ctx in contexts:
        try:
            got = ctx.evaluate(_PAGE_DETECT_JS)
        except Exception as exc:  # noqa: BLE001
            # 跨域 iframe 可能拒绝 evaluate，换下一个
            if ctx is page:
                # 主文档失败仍记一笔，便于排障；不立刻返回以免漏掉其它 frame
                _ = exc
            continue
        if isinstance(got, dict) and got.get("hit"):
            return True, str(got.get("via") or "page")
    # URL 启发式
    try:
        url = str(getattr(page, "url", "") or "")
    except Exception:  # noqa: BLE001
        url = ""
    if looks_like_captcha_text(url):
        return True, f"url:{url[:120]}"
    return False, ""


def solve_captcha_with_jfbym(page: Any, *, stage: str = "") -> bool:
    """兼容历史调用，返回未处理，不能将检测结果冒充验证成功。"""
    return False


def _notify_human(reason: str) -> None:
    """尽量发群通知；失败忽略。"""
    try:
        from taskhub_feishu import notify_text

        notify_text(
            f"[抖店上架] 出现验证码，请在浏览器完成滑块/图形验证后继续。\n原因: {reason}",
            channel="alert",
            strict=False,
        )
    except Exception:  # noqa: BLE001
        pass


def wait_for_human_captcha(
    *,
    page: Any = None,
    reason: str = "",
    timeout_s: float | None = None,
    poll_s: float | None = None,
) -> None:
    """阻塞直到页面上看不到验证码，或超时。

    无 page 时：仍阻塞 ``timeout_s``，期间每轮打印提示（适合接口侧仅知文案）。
    关闭等待（``DOUDIAN_CAPTCHA_WAIT=0``）时改为抛 ``CaptchaDetected``。
    """
    log = get_logger("doudian.publish.human_gate")
    why = (reason or "检测到滑块/图形验证码").strip()
    if not _env_bool("DOUDIAN_CAPTCHA_WAIT", True):
        raise CaptchaDetected(why)

    timeout = (
        float(timeout_s)
        if timeout_s is not None
        else _env_float("DOUDIAN_CAPTCHA_WAIT_SECONDS", 600.0)
    )
    poll = (
        float(poll_s)
        if poll_s is not None
        else _env_float("DOUDIAN_CAPTCHA_POLL_SECONDS", 3.0)
    )
    poll = max(0.5, poll)
    timeout = max(1.0, timeout)

    log.warning("步骤:验证码阻塞等待 reason=%s timeout=%ss", why, timeout)
    print(
        f"\n[人工处理] {why}\n"
        f"请在已打开的抖店 Chrome 窗口完成滑块/图形验证；"
        f"完成后脚本将自动继续（最长 {timeout:.0f}s）。\n",
        file=sys.stderr,
        flush=True,
    )
    _notify_human(why)

    deadline = time.time() + timeout
    # 若一开始就能确认页面无码且仅有文案提示，仍至少等一轮，避免闪断
    first = True
    while time.time() < deadline:
        if page is not None:
            showing, via = page_shows_captcha(page)
            if not showing and not first:
                log.info("步骤:验证码已消失 via_was=%s", via or "-")
                print("[人工处理] 未再检测到验证码，继续执行。", file=sys.stderr, flush=True)
                return
            if not showing and first:
                # 接口报错但页面已无码：再确认一轮后放行
                first = False
                time.sleep(min(poll, 2.0))
                showing2, _ = page_shows_captcha(page)
                if not showing2:
                    log.info("步骤:验证码页面已清除，继续")
                    return
            first = False
        else:
            first = False
        time.sleep(poll)

    raise CaptchaWaitTimeout(f"等待人工验证超时（{timeout:.0f}s）: {why}")


def ensure_page_no_captcha(page: Any, *, stage: str = "") -> None:
    """检测到验证时进入现有人工等待流程。"""
    showing, via = page_shows_captcha(page)
    if not showing:
        return
    reason = f"{stage + ': ' if stage else ''}页面验证码 ({via})"
    wait_for_human_captcha(page=page, reason=reason)


def maybe_wait_on_error_text(
    *parts: Any,
    page: Any = None,
    stage: str = "",
) -> bool:
    """若错误文案像验证码则阻塞等待；返回是否触发了等待。"""
    if not looks_like_captcha_text(*parts):
        return False
    reason = f"{stage + ': ' if stage else ''}{'; '.join(str(p) for p in parts if p)[:200]}"
    wait_for_human_captcha(page=page, reason=reason)
    return True
