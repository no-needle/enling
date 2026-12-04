# -*- coding: utf-8 -*-
"""滑块 / 图形验证码：统一先走云码自动过，失败再阻塞等人工。

场景
----
抖店登录发码、创建页或接口返回提示出现双缺口滑块时，统一处理顺序：

1. **元素识别**：定位拼图小块 + 缺口背景 + 拖动把手（主文档/iframe）
2. **取双图**（云码「滑块缺口类」）：``slide_image`` + **还原后的**
   ``background_image``（先藏拼图块再截 / 或下 CDN）
3. 云码 ``recognize_slider_pair_distance``（type ``22222``）
4. 失败时回退单图 20225 + 本地多峰纠偏
5. 按背景图宽 / CSS 宽缩放 → ``human_drag``；多次不过再人工

配置（根 ``.env`` + ``doudian/.env``）
------------------------------------
- ``JFBYM_TOKEN``：云码凭据（根 ``.env``，公共层加载）
- ``DOUDIAN_CAPTCHA_JFBYM``：``0`` 关闭云码自动过（直接等人工）；默认开启
- ``DOUDIAN_CAPTCHA_JFBYM_ATTEMPTS``：云码拖动最大尝试次数，默认 ``3``
- ``DOUDIAN_CAPTCHA_WAIT``：``0`` 关闭人工等待（检测到直接抛错）；默认开启
- ``DOUDIAN_CAPTCHA_WAIT_SECONDS``：人工最长等待秒数，默认 ``600``
- ``DOUDIAN_CAPTCHA_POLL_SECONDS``：轮询间隔，默认 ``3``

知识点
------
- 云码只返回「提交图上的像素距离」；元素截图是设备像素、拖动是 CSS 像素，
  必须按 ``css_width / img_width`` 缩放后再拖
- 可选发飞书群 Webhook（``FEISHU_WEBHOOK_ALERT`` / 默认 URL）提醒人工
"""

from __future__ import annotations

# os：读等待开关与超时。
import os

# sys：stderr 提示人工。
import sys

# time：轮询 sleep。
import time

# typing：可选 Playwright page。
from typing import Any

from common.runlog import get_logger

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
    只 ``page.evaluate`` 主文档会漏检，进而跳过云码。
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


# —— 云码自动过滑块（元素识别 + 官方双图）——
# 对照 https://www.jfbym.com 文档「滑块缺口类」：
#   slide_image / background_image / token / type
# 背景图需还原（不要叠着拼图块）。iframe 内 locator 已含偏移。
_LOCATE_CAPTCHA_JS = """
() => {
  const visible = (n) => {
    if (!n) return false;
    const st = window.getComputedStyle(n);
    return !!(st && st.display !== 'none' && st.visibility !== 'hidden'
      && n.offsetParent !== null);
  };
  const cssUrl = (bi) => {
    const m = String(bi || '').match(/url\\([\"']?(.*?)[\"']?\\)/);
    return m ? m[1] : '';
  };
  document.querySelectorAll(
    '[data-doudian-jfbym-bg],[data-doudian-jfbym-drag],[data-doudian-jfbym-panel],[data-doudian-jfbym-piece]'
  ).forEach(n => {
    n.removeAttribute('data-doudian-jfbym-bg');
    n.removeAttribute('data-doudian-jfbym-drag');
    n.removeAttribute('data-doudian-jfbym-panel');
    n.removeAttribute('data-doudian-jfbym-piece');
  });

  const rootSels = [
    '#captcha_container', '#vc_captcha_box', '.vc-captcha-verify',
    '#ecomLoginForm-slide-container', '#slideBg',
    '[class*="captcha-verify"]', '[class*="captcha_verify"]',
    '[class*="CaptchaVerify"]', '[class*="captcha-wrapper"]'
  ];
  let root = null;
  for (const s of rootSels) {
    const n = document.querySelector(s);
    if (n && visible(n)) { root = n; break; }
  }
  if (!root) {
    const all = document.querySelectorAll('div, section, aside');
    let best = null, bestArea = 1e15;
    for (const n of all) {
      if (!visible(n)) continue;
      const t = n.innerText || '';
      if (!(t.includes('请完成下列验证') || t.includes('拖动完成上方拼图')
          || t.includes('按住左边按钮拖动'))) continue;
      const a = n.offsetWidth * n.offsetHeight;
      if (a >= 200*150 && a < bestArea) { best = n; bestArea = a; }
    }
    root = best;
  }
  if (!root) return null;

  // 缺口背景：取 root 内最大的可见图。
  // 旧逻辑要求面积 < root*0.98，会把「铺满 captcha 盒」的真底图误拒
  // （#slideBg / 紧包一层的容器上尤其常见）→ 定位失败立刻转人工。
  let bg = null, bgKind = '', bgSrc = '', bgArea = 0;
  const rootArea = Math.max(1, root.offsetWidth * root.offsetHeight);
  const considerBg = (n, kind, src) => {
    if (!n || !visible(n)) return;
    const w = n.offsetWidth, h = n.offsetHeight;
    if (w < 120 || h < 60) return;
    // 明显大于 root 的装饰层不要（容许略大于 root，高分屏/圆角盒）
    if (w > root.offsetWidth * 1.15 || h > root.offsetHeight * 1.25) return;
    const a = w * h;
    if (a <= bgArea) return;
    // 过小碎片（相对 root）跳过，避免把拼图块当背景
    if (a < rootArea * 0.18 && a < 120 * 80) return;
    bg = n; bgKind = kind; bgSrc = src || ''; bgArea = a;
  };
  for (const n of root.querySelectorAll('img')) {
    considerBg(n, 'img', n.currentSrc || n.src || '');
  }
  for (const n of root.querySelectorAll('canvas')) considerBg(n, 'canvas', '');
  for (const n of root.querySelectorAll('*')) {
    const u = cssUrl(window.getComputedStyle(n).backgroundImage || '');
    if (u) considerBg(n, 'css-bg', u);
  }
  const slideBg = root.querySelector('#slideBg') || document.querySelector('#slideBg');
  if (slideBg && visible(slideBg)) {
    const u = cssUrl(window.getComputedStyle(slideBg).backgroundImage);
    considerBg(slideBg, u ? 'css-bg' : 'box', u);
  }
  // root 自身带背景图时也算（紧包一层的情况）
  if (!bg) {
    const u = cssUrl(window.getComputedStyle(root).backgroundImage || '');
    if (u) considerBg(root, 'css-bg', u);
    else if (root.tagName === 'CANVAS' || root.tagName === 'IMG') {
      considerBg(root, root.tagName === 'CANVAS' ? 'canvas' : 'img',
        root.currentSrc || root.src || '');
    }
  }
  if (!bg) return {
    hit: true, hasBg: false, hasPiece: false, hasDrag: false,
    reason: 'no-bg-in-root', rootTag: root.tagName || '',
    rootW: root.offsetWidth, rootH: root.offsetHeight
  };

  bg.setAttribute('data-doudian-jfbym-bg', '1');
  const bgRect = bg.getBoundingClientRect();

  // 拼图小块：落在背景左区、近似方形的小 img/canvas/div（官方 slide_image）
  let piece = null, pieceArea = 0, pieceSrc = '';
  const considerPiece = (n) => {
    if (!n || !visible(n) || n === bg) return;
    const w = n.offsetWidth, h = n.offsetHeight;
    if (w < 28 || w > 100 || h < 28 || h > 100) return;
    const ratio = w / Math.max(1, h);
    if (ratio < 0.5 || ratio > 2.0) return;
    const r = n.getBoundingClientRect();
    if (r.bottom < bgRect.top + 4 || r.top > bgRect.bottom - 4) return;
    // 水平：背景左 45% 内（拼图块初始位置）
    if (r.left > bgRect.left + bgRect.width * 0.45) return;
    const a = w * h;
    if (a <= pieceArea) return;
    piece = n; pieceArea = a;
    pieceSrc = (n.currentSrc || n.src || cssUrl(window.getComputedStyle(n).backgroundImage) || '');
  };
  root.querySelectorAll('img, canvas, div').forEach(considerPiece);
  if (piece) piece.setAttribute('data-doudian-jfbym-piece', '1');

  let panel = bg;
  let p = bg.parentElement;
  for (let i = 0; i < 4 && p && p !== root; i++, p = p.parentElement) {
    if (!visible(p)) continue;
    const w = p.offsetWidth, h = p.offsetHeight;
    if (w < bg.offsetWidth * 0.9 || h < bg.offsetHeight * 0.9) continue;
    if (w > bg.offsetWidth * 1.35 || h > bg.offsetHeight * 1.6) break;
    panel = p;
  }
  panel.setAttribute('data-doudian-jfbym-panel', '1');

  const dragSels = [
    '[class*="dragger"]', '[class*="drag-btn"]', '[class*="drag_btn"]',
    '[class*="slider-btn"]', '[class*="slider_btn"]', '[class*="slide-btn"]',
    '[class*="captcha-slider"]', '.tc-slider-normal', '#tcaptcha_drag_thumb',
    '[class*="slider"] [class*="btn"]'
  ];
  let drag = null;
  const seen = new Set();
  const considerDrag = (n) => {
    if (!n || seen.has(n) || !visible(n)) return;
    seen.add(n);
    const w = n.offsetWidth, h = n.offsetHeight;
    if (w < 24 || w > 110 || h < 16 || h > 70) return;
    const r = n.getBoundingClientRect();
    if (r.top < bgRect.bottom - 8) return;
    if (!drag || r.left < drag.getBoundingClientRect().left) drag = n;
  };
  for (const s of dragSels) root.querySelectorAll(s).forEach(considerDrag);
  if (!drag) root.querySelectorAll('*').forEach(considerDrag);
  if (drag) drag.setAttribute('data-doudian-jfbym-drag', '1');

  return {
    hit: true,
    hasBg: true,
    hasPiece: !!piece,
    hasDrag: !!drag,
    bgKind,
    bgSrc,
    pieceSrc,
    cssW: bg.offsetWidth,
    cssH: bg.offsetHeight,
    pieceCssW: piece ? piece.offsetWidth : 0,
    pieceCssH: piece ? piece.offsetHeight : 0,
    panelCssW: panel.offsetWidth,
    panelCssH: panel.offsetHeight
  };
}
"""

_HIDE_PIECE_JS = """
() => {
  const p = document.querySelector('[data-doudian-jfbym-piece="1"]');
  if (!p) return false;
  window.__doudian_piece_vis = p.style.visibility;
  p.style.visibility = 'hidden';
  return true;
}
"""

_SHOW_PIECE_JS = """
() => {
  const p = document.querySelector('[data-doudian-jfbym-piece="1"]');
  if (!p) return false;
  p.style.visibility = (window.__doudian_piece_vis || '');
  window.__doudian_piece_vis = null;
  return true;
}
"""

# 点「刷新」换一张新图（验证超时 / 拖错后题图往往已作废）。
_REFRESH_CAPTCHA_JS = """
() => {
  const visible = (n) => {
    if (!n) return false;
    const st = window.getComputedStyle(n);
    return !!(st && st.display !== 'none' && st.visibility !== 'hidden'
      && n.offsetParent !== null);
  };
  const cands = document.querySelectorAll(
    '[class*="refresh"], [class*="reload"], a, span, div, button'
  );
  for (const n of cands) {
    if (!visible(n)) continue;
    const t = (n.innerText || '').trim();
    const cls = String(n.className || '');
    if (t === '刷新' || cls.includes('refresh') || cls.includes('reload')) {
      n.click();
      return true;
    }
  }
  return false;
}
"""


def _png_size(data: bytes) -> tuple[int, int] | None:
    """只读 PNG 文件头取 (宽, 高)；不是 PNG 返回 None。

    知识点：PNG 第 16~24 字节即 IHDR 的宽/高（大端 4 字节各一），
    无需引入图像库就能算云码距离的缩放比例。
    """
    # struct：标准库，按大端格式解析二进制文件头。
    import struct

    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _scaled_drag_distance(
    distance_img_px: float, *, img_width: float, css_width: float
) -> float:
    """云码距离（提交图像素）→ 页面拖动距离（CSS 像素）。

    元素截图是设备像素，``page.mouse`` 用 CSS 像素；高分屏下两者
    不等，必须按 ``css_width / img_width`` 缩放，否则系统性拖过头。
    """
    if img_width <= 0 or css_width <= 0:
        return float(distance_img_px)
    return float(distance_img_px) * float(css_width) / float(img_width)


def _jfbym_attempts() -> int:
    """云码最大尝试次数：``DOUDIAN_CAPTCHA_JFBYM_ATTEMPTS``，默认 3。"""
    try:
        return max(1, int(_env_float("DOUDIAN_CAPTCHA_JFBYM_ATTEMPTS", 3.0)))
    except Exception:  # noqa: BLE001
        return 3


def _page_contexts(page: Any) -> list[Any]:
    """可 evaluate 的上下文：主页面 + 各 iframe（验证码常在 iframe 内）。"""
    contexts: list[Any] = [page]
    try:
        for frame in list(getattr(page, "frames", []) or []):
            if frame is not page:
                contexts.append(frame)
    except Exception:  # noqa: BLE001
        pass
    return contexts


def _click_captcha_refresh(contexts: list[Any]) -> bool:
    """在任意上下文点到验证码「刷新」即返回 True。"""
    for ctx in contexts:
        try:
            if ctx.evaluate(_REFRESH_CAPTCHA_JS):
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _fetch_image_bytes(
    *,
    page: Any,
    ctx: Any,
    url: str,
) -> bytes:
    """从背景 URL 拉字节：优先 frame.fetch（带 Cookie），再 page.request。

    知识点：验证码图常挂 CDN 且要登录态；iframe 内 ``fetch(credentials)``
    最贴近页面；跨域失败再用 Playwright ``APIRequest``（共享浏览器 Cookie）。
    """
    raw = (url or "").strip()
    if not raw:
        return b""
    # data URL 直接解码，避免多余网络
    if raw.lower().startswith("data:") and "," in raw:
        # base64：标准库，解码 data-URL 里的图片字节。
        import base64

        try:
            return base64.b64decode(raw.split(",", 1)[1])
        except Exception:  # noqa: BLE001
            return b""
    if raw.startswith("http"):
        try:
            raw_list = ctx.evaluate(
                """async (u) => {
                  const r = await fetch(u, {credentials: 'include'});
                  if (!r.ok) throw new Error('fetch ' + r.status);
                  const buf = await r.arrayBuffer();
                  return Array.from(new Uint8Array(buf));
                }""",
                raw,
            )
            if isinstance(raw_list, list) and raw_list:
                return bytes(raw_list)
        except Exception:  # noqa: BLE001
            pass
        try:
            resp = page.request.get(raw)
            if resp.ok:
                return resp.body()
        except Exception:  # noqa: BLE001
            pass
    return b""


def _canvas_png_bytes(ctx: Any) -> bytes:
    """把已标记的背景 canvas 导出为 PNG bytes。"""
    try:
        data_url = ctx.evaluate(
            """() => {
              const c = document.querySelector('[data-doudian-jfbym-bg=\"1\"]');
              if (!c || c.tagName !== 'CANVAS') return '';
              return c.toDataURL('image/png');
            }"""
        )
    except Exception:  # noqa: BLE001
        return b""
    if not isinstance(data_url, str) or "," not in data_url:
        return b""
    import base64

    try:
        return base64.b64decode(data_url.split(",", 1)[1])
    except Exception:  # noqa: BLE001
        return b""


def _screenshot_marked(ctx: Any, attr: str, *, fallback_w: float = 0.0) -> tuple[bytes, float]:
    """截已打标元素，返回 (png, css_width)。"""
    try:
        loc = ctx.locator(f'[{attr}="1"]').first
        png = loc.screenshot(type="png", timeout=8_000)
        box = loc.bounding_box()
        w = float((box or {}).get("width") or fallback_w or 0)
        if png and w > 0:
            return png, w
    except Exception:  # noqa: BLE001
        pass
    return b"", 0.0


def _acquire_slider_pair_images(
    page: Any,
    ctx: Any,
    meta: dict[str, Any],
) -> tuple[bytes, bytes, float, str]:
    """取官方双图：``slide_image`` + 还原后的 ``background_image``。

    :return: ``(slide_bytes, bg_bytes, bg_css_width, source)``

    背景还原
    --------
    文档要求「背景图需还原」：优先下载 CDN ``bgSrc``（通常已是缺口底图）；
    否则先 ``visibility:hidden`` 藏拼图块再截背景元素，避免小块叠在大图上。
    """
    css_w = float(meta.get("cssW") or meta.get("panelCssW") or 0)
    bg_src = str(meta.get("bgSrc") or "").strip()
    piece_src = str(meta.get("pieceSrc") or "").strip()

    # —— slide_image：拼图小块 ——
    slide, _sw = _screenshot_marked(
        ctx, "data-doudian-jfbym-piece", fallback_w=float(meta.get("pieceCssW") or 0)
    )
    if not slide and piece_src:
        slide = _fetch_image_bytes(page=page, ctx=ctx, url=piece_src)

    # —— background_image：还原背景 ——
    bg = b""
    source = "none"
    if bg_src:
        bg = _fetch_image_bytes(page=page, ctx=ctx, url=bg_src)
        if bg:
            source = "fetch-bg"
    if not bg:
        # 藏拼图块后再截，满足「背景需还原」
        try:
            ctx.evaluate(_HIDE_PIECE_JS)
            time.sleep(0.05)
            bg, w2 = _screenshot_marked(
                ctx, "data-doudian-jfbym-bg", fallback_w=css_w
            )
            if bg:
                css_w = w2 or css_w
                source = "screenshot-bg-restored"
            else:
                bg, w2 = _screenshot_marked(
                    ctx, "data-doudian-jfbym-panel", fallback_w=css_w
                )
                if bg:
                    css_w = w2 or css_w
                    source = "screenshot-panel-restored"
        finally:
            try:
                ctx.evaluate(_SHOW_PIECE_JS)
            except Exception:  # noqa: BLE001
                pass
    if not bg and str(meta.get("bgKind") or "") == "canvas":
        bg = _canvas_png_bytes(ctx)
        if bg:
            source = "canvas"

    return slide, bg, css_w, source


def _acquire_captcha_image(
    page: Any,
    ctx: Any,
    meta: dict[str, Any],
) -> tuple[bytes, float, str]:
    """单图兜底（type=20225）：优先截拼图面板。"""
    css_w = float(meta.get("cssW") or meta.get("panelCssW") or 0)
    for attr, source, width_key in (
        ("data-doudian-jfbym-panel", "screenshot-panel", "panelCssW"),
        ("data-doudian-jfbym-bg", "screenshot-bg", "cssW"),
    ):
        png, w = _screenshot_marked(
            ctx, attr, fallback_w=float(meta.get(width_key) or css_w)
        )
        if png:
            return png, w, source
    src = str(meta.get("bgSrc") or "").strip()
    if src:
        data = _fetch_image_bytes(page=page, ctx=ctx, url=src)
        if data:
            return data, css_w, "fetch"
    return b"", css_w, "none"


def _disambiguate_drag_distance(
    image_bytes: bytes,
    jfbym_dx_img: float,
    *,
    img_width: float,
) -> tuple[float, str]:
    """双缺口干扰口纠偏：云码距离若贴近次峰，改用本地轮廓主峰。

    知识点
    ------
    抖店双缺口常见「小干扰口在中、真缺口在右」。云码单值距离偶发咬干扰口；
    本地 ``find_gap_box``（拼图轮廓 matchTemplate）会出多峰，主峰通常是
    与拼图块同形同大的真缺口。当二者差超过约 12% 图宽且本地置信够高时，
    **以本地主峰 dx 覆盖云码**（仍先问云码；只在明显冲突时纠偏）。

    :return: ``(dx_in_image_pixels, reason)``
    """
    jdx = float(jfbym_dx_img)
    try:
        from common.captcha.slider_double import find_gap_box

        box = find_gap_box(image_bytes)
    except Exception:  # noqa: BLE001
        return jdx, "jfbym"
    local_dx = float(box.get("dx") or 0)
    score = float(box.get("score") or 0)
    method = str(box.get("method") or "")
    if local_dx <= 0 or method != "edge_match" or score < 0.32:
        return jdx, "jfbym"
    # 差值相对图宽过小 → 认为云码与本地一致
    thresh = max(28.0, float(img_width) * 0.12) if img_width > 0 else 28.0
    if abs(local_dx - jdx) < thresh:
        return jdx, "jfbym"
    # 冲突：采用本地主峰（抗干扰口）
    return local_dx, f"local_edge(score={score:.2f},jfbym={jdx:.1f})"


def _image_width_px(data: bytes) -> float:
    """读提交图宽度（PNG 头；JPEG 用简易扫描；失败返回 0）。"""
    size = _png_size(data)
    if size:
        return float(size[0])
    # JPEG：搜 SOF0/SOF2 段里的高宽（大端）。标准库即可，免 OpenCV。
    if len(data) > 4 and data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2):  # SOF
                # struct：解 JPEG SOF 段宽高。
                import struct

                _h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                return float(w)
            if marker == 0xD9:  # EOI
                break
            if marker in (0xD8, 0x01) or (0xD0 <= marker <= 0xD7):
                i += 2
                continue
            if i + 3 >= len(data):
                break
            import struct

            seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
            i += 2 + seg_len
    return 0.0


def solve_captcha_with_jfbym(page: Any, *, stage: str = "") -> bool:
    """统一用云码过当前页的双缺口滑块；成功返回 True。

    流程（官方双图优先）
    --------------------
    1. DOM/iframe 定位拼图块 + 还原背景 + 拖动把手
    2. 取 ``slide_image`` + ``background_image``（背景需还原）
    3. ``recognize_slider_pair_distance``（type ``22222``）
    4. 双图失败再回退单图 20225 + 本地多峰纠偏
    5. 缩放后 ``human_drag``；刷新重试至上限
    """
    log = get_logger("doudian.publish.human_gate")
    if page is None:
        return False
    if not _env_bool("DOUDIAN_CAPTCHA_JFBYM", True):
        log.info("步骤:云码自动过已关闭(DOUDIAN_CAPTCHA_JFBYM=0) stage=%s", stage)
        return False
    try:
        from common.envload import load_envs

        load_envs("doudian")
        from common.jfbym import JfbymClient

        client = JfbymClient()
    except Exception as exc:  # noqa: BLE001
        log.warning("步骤:云码客户端初始化失败，转人工: %s", exc)
        return False
    if not client.token_configured:
        log.warning("步骤:未配置 JFBYM_TOKEN，云码自动过跳过，转人工")
        return False

    try:
        from common.captcha.slider_double import human_drag
    except Exception as exc:  # noqa: BLE001
        log.warning("步骤:拖动工具不可用，转人工: %s", exc)
        return False

    attempts = _jfbym_attempts()
    for attempt in range(1, attempts + 1):
        contexts = _page_contexts(page)
        ctx_hit: Any = None
        meta: dict[str, Any] | None = None
        # 验证码壳已出、图还在加载：hit 但无 bg 时记下便于日志，不立刻放弃
        partial_hit: dict[str, Any] | None = None
        for ctx in contexts:
            try:
                got = ctx.evaluate(_LOCATE_CAPTCHA_JS)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(got, dict) or not got.get("hit"):
                continue
            if got.get("hasBg"):
                ctx_hit, meta = ctx, got
                break
            if partial_hit is None:
                partial_hit = got
        if ctx_hit is None or meta is None:
            log.warning(
                "步骤:云码过码未定位到缺口背景元素 attempt=%s/%s partial=%s",
                attempt,
                attempts,
                (partial_hit or {}).get("reason")
                or (("hit-no-bg" if partial_hit else "no-hit")),
            )
            # 图可能尚未渲染：等待/刷新后重试，禁止首败即转人工
            if attempt < attempts:
                if partial_hit is not None:
                    _click_captcha_refresh(contexts)
                time.sleep(1.2)
                continue
            return False
        if not meta.get("hasDrag"):
            log.warning(
                "步骤:云码过码未定位到拖动把手 attempt=%s/%s hasPiece=%s",
                attempt,
                attempts,
                meta.get("hasPiece"),
            )
            if attempt < attempts:
                _click_captcha_refresh(contexts)
                time.sleep(1.2)
                continue
            return False

        slide_png, bg_png, css_w, source = _acquire_slider_pair_images(
            page, ctx_hit, meta
        )
        distance = 0.0
        dist_via = ""
        img_w = 0.0

        if slide_png and bg_png and css_w > 0:
            log.info(
                "步骤:双图已取 slide=%sB bg=%sB source=%s css_w=%.0f attempt=%s",
                len(slide_png),
                len(bg_png),
                source,
                css_w,
                attempt,
            )
            try:
                distance = client.recognize_slider_pair_distance(
                    slide_image=slide_png,
                    background_image=bg_png,
                )
                dist_via = "pair-22222"
                img_w = _image_width_px(bg_png) or css_w
            except Exception as exc:  # noqa: BLE001
                log.warning("步骤:云码双图识别失败，回退单图: %s", exc)
                slide_png = b""  # 触发下方单图分支

        if not dist_via:
            # 回退：单图 20225（不要传 extra）+ 本地纠偏
            png, css_w2, source2 = _acquire_captcha_image(page, ctx_hit, meta)
            css_w = css_w2 or css_w
            source = source2 or source
            if not png or css_w <= 0:
                log.warning("步骤:缺口取图失败 attempt=%s source=%s", attempt, source)
                _click_captcha_refresh(contexts)
                time.sleep(1.0)
                continue
            try:
                distance = client.recognize_slider_distance(png, extra=None)
            except Exception as exc:  # noqa: BLE001
                log.warning("步骤:云码单图识别失败 attempt=%s: %s", attempt, exc)
                _click_captcha_refresh(contexts)
                time.sleep(1.0)
                continue
            img_w = _image_width_px(png) or css_w
            distance, dist_via = _disambiguate_drag_distance(
                png, distance, img_width=img_w
            )
            dist_via = f"single-20225/{dist_via}"

        dx = _scaled_drag_distance(distance, img_width=img_w or css_w, css_width=css_w)
        log.info(
            "步骤:云码过码 stage=%s attempt=%s source=%s via=%s distance=%.1f img_w=%.0f css_w=%.0f dx=%.1f",
            stage or "-",
            attempt,
            source,
            dist_via,
            distance,
            img_w or css_w,
            css_w,
            dx,
        )
        if dx < 10 or dx > css_w * 1.15:
            log.warning("步骤:云码距离异常 dx=%.1f css_w=%.0f，刷新换图", dx, css_w)
            _click_captcha_refresh(contexts)
            time.sleep(1.0)
            continue

        try:
            drag_loc = ctx_hit.locator('[data-doudian-jfbym-drag="1"]').first
            human_drag(page, drag_loc, dx, 0.0)
        except Exception as exc:  # noqa: BLE001
            log.warning("步骤:云码过码拖动失败 attempt=%s: %s", attempt, exc)
            _click_captcha_refresh(contexts)
            time.sleep(1.0)
            continue

        time.sleep(1.5)
        showing, _via = page_shows_captcha(page)
        if not showing:
            log.info("步骤:云码过码成功 stage=%s attempt=%s", stage or "-", attempt)
            return True
        log.warning("步骤:云码拖动后验证码仍在，刷新重试 attempt=%s", attempt)
        _click_captcha_refresh(contexts)
        time.sleep(1.2)
    return False


def _notify_human(reason: str) -> None:
    """尽量发群通知；失败忽略。"""
    try:
        from common.feishu import notify_text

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
    """页面若有验证码：先统一云码自动过，仍不过再进入人工等待。"""
    showing, via = page_shows_captcha(page)
    if not showing:
        return
    if solve_captcha_with_jfbym(page, stage=stage):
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
