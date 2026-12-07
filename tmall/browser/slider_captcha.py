# -*- coding: utf-8 -*-
"""千牛 / 淘宝登录人机滑块：对齐影刀 ``activity_jfbym.ali_slider_captcha`` 接云码。

为什么单独做
------------
抖店 ``human_gate`` 面向字节双缺口 DOM（``data-doudian-jfbym-*`` / type
``22222``→``20225``），识别不了阿里 ``#nocaptcha`` / 拼图滑块。天猫登录应走
影刀阿里滑块约定：云码 **type=``20226``**，tip（约高 30）与底图（约高 180）
上下拼接后识距，再按 ``(distance-24-10)/320 * bg_css_w`` 换算拖距。
纯轨道「向右滑动验证」不调云码：慢速拖到右端（无过冲，约 3 秒），通过后靠
「验证通过」/ ``btn_ok`` 判定，避免手柄仍在误判未过码。

知识点速览
----------
- Playwright ``page.on("response")``：抓 data-URL / 图片响应体当原图来源
- OpenCV：垂直拼接 tip+bg（不引入 Pillow）
- ``common.jfbym.JfbymClient.recognize``：单图 type ``20226``
- ``common.captcha.human_drag``：拟人轨迹拖动手柄
- 腾讯 iframe 出现时回退 ``solve_tencent_slider_with_jfbym``（已有公共能力）

标准库 / 第三方
--------------
"""

from __future__ import annotations

# base64：解析 data-URL 图片体。
import base64

# os：读可选重试次数等环境变量。
import os

# time：短睡等待图片落袋 / 拖后判定。
import time

# typing：Playwright page / 可选 client。
from typing import Any, Callable

# numpy / cv2：解码 PNG、按高挑 tip/bg、垂直拼接后再编码。
import cv2
import numpy as np

# common.captcha：拟人拖动；腾讯分支复用云码双缺口。
from common.captcha import human_drag
from common.captcha.slider_double import SliderCaptchaError

# common.jfbym：HTTP 识距；凭据读根 .env 的 JFBYM_TOKEN。
from common.jfbym import JfbymClient, JfbymError

# common.runlog：步骤日志，禁止打印 token。
from common.runlog import get_logger

# 影刀 ali_slider_captcha 的云码产品 type；暂不写入 common.jfbym.types。
ALI_SLIDER_TYPE = "20226"

# 仅「可操作」人机才过码：页面上常驻的 #nocaptcha / baxia 壳不能当已出滑块，
# 否则会误进云码重试，发码后明明没滑块却卡住。
DRAG_SEL = (
    "#nc_1_n1z, "
    ".btn_slide, "
    ".nc_iconfont.btn_slide, "
    "#nc_1_n1z .nc_iconfont, "
    "[class*='slider-btn'], "
    "[class*='slide-btn']"
)

# 纯 NC 轨道（「向右滑动验证」）：宽度比整块 #nocaptcha 更接近真实拖距。
TRACK_SEL = (
    "#nc_1_n1t, "
    "#nc_1_scale, "
    ".nc_scale, "
    ".nc-lang-cnt, "
    "#nc_1_wrapper .nc_scale"
)

# 拼图/处罚层（比裸 nocaptcha 更强的信号）。
PUZZLE_SEL = (
    "#baxia-dialog-content, "
    ".baxia-dialog-content, "
    "iframe[src*='punish'], "
    "#tcaptcha_iframe, "
    "#tcaptcha_iframe_dy, "
    "iframe[src*='turing.captcha']"
)

PANEL_SEL = (
    "#nocaptcha, "
    ".nc-container, "
    "#nc_1_wrapper, "
    "#baxia-dialog-content, "
    ".baxia-dialog-content"
)

REFRESH_SEL = (
    ".nc_iconfont.btn_refresh, "
    "#nc_1_refresh1, "
    "[aria-label*='刷新'], "
    "a[class*='refresh']"
)

# 明确要求拖动的文案；避免单独「安全验证」误伤普通提示。
CAPTCHA_TEXTS = (
    "请完成验证",
    "拖动滑块",
    "点击按钮开始验证",
    "请按住滑块",
    "向右拖动",
    "向右滑动验证",
    "拖动完成上方拼图",
)

# 纯轨道 NC（无拼图缺口）：文案命中则优先慢速拖到底，不先走云码拼图。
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

# 慢拖参数：纯 NC 对速度敏感，过快/过冲易失败；不改 common.human_drag 默认。
_NC_DRAG_STEPS = 78
_NC_DRAG_HOLD_MS = 320
_NC_DRAG_SETTLE_MS = 1_200

# 影刀按高度挑 tip / 底图（容差 ±5）。
_TIP_H = 30
_BG_H = 180
_H_TOL = 5
# 影刀原图约定宽 320，滑块半宽等补偿见 distance_to_drag_px。
_NATIVE_BG_W = 320.0


class TmallSliderError(RuntimeError):
    """千牛登录人机滑块自动处理失败。"""


def distance_to_drag_px(distance: float, *, background_css_width: float) -> float:
    """影刀换算：``(distance - 24 - 10) / 320 * background_css_width``。

    ``distance`` 为云码 20226 返回的像素值（相对原生 320 宽底图）；
    ``background_css_width`` 为页面上底图/轨道的 CSS 宽。
    """
    pct = (float(distance) - 24.0 - 10.0) / _NATIVE_BG_W
    return float(background_css_width) * pct


def join_tip_and_background(tip_png: bytes, bg_png: bytes, *, gap: int = 11) -> bytes:
    """把 tip 图叠在底图上方（中间留白 ``gap`` 像素），对齐影刀 ``join_images``。

    返回 PNG bytes，供云码 type 20226 单图识别。
    """
    tip = _decode_bgr(tip_png)
    bg = _decode_bgr(bg_png)
    tip_h, tip_w = tip.shape[:2]
    bg_h, bg_w = bg.shape[:2]
    out_w = max(tip_w, bg_w)
    out_h = tip_h + int(gap) + bg_h
    canvas = np.full((out_h, out_w, 3), 255, dtype=np.uint8)
    canvas[0:tip_h, 0:tip_w] = tip
    y1 = tip_h + int(gap)
    canvas[y1 : y1 + bg_h, 0:bg_w] = bg
    ok, buf = cv2.imencode(".png", canvas)
    if not ok:
        raise TmallSliderError("拼接阿里滑块图失败")
    return bytes(buf)


def _decode_bgr(data: bytes) -> np.ndarray:
    arr = np.frombuffer(bytes(data or b""), dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise TmallSliderError("无法解码阿里滑块图片")
    return img


def _image_height(data: bytes) -> int | None:
    try:
        img = _decode_bgr(data)
    except TmallSliderError:
        return None
    return int(img.shape[0])


def _h_match(h: int | None, target: int) -> bool:
    return h is not None and abs(int(h) - int(target)) <= _H_TOL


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


def _pick_panel(page: Any) -> Any | None:
    for scope in _scopes(page):
        hit = _find_visible(scope, PANEL_SEL)
        if hit is not None:
            return hit
    return None


def _pick_track(page: Any) -> Any | None:
    """优先取 NC 轨道节点，避免用整块 nocaptcha 宽算出过大拖距。"""
    for scope in _scopes(page):
        hit = _find_visible(scope, TRACK_SEL)
        if hit is not None:
            return hit
    return _pick_panel(page)


def _looks_like_pure_nc(page: Any) -> bool:
    """「向右滑动验证」类纯轨道：文案命中且无拼图提示时优先慢速拖到底。"""
    if _tencent_iframe_visible(page):
        return False
    for scope in _scopes(page):
        try:
            if scope.locator("#baxia-dialog-content, .baxia-dialog-content").first.is_visible():
                return False
        except Exception:  # noqa: BLE001
            pass
    if _scope_has_text(page, ("拖动完成上方拼图", "拼图验证")):
        return False
    return _scope_has_text(page, PURE_NC_TEXTS)


def _click_refresh(page: Any) -> bool:
    for scope in _scopes(page):
        hit = _find_visible(scope, REFRESH_SEL)
        if hit is None:
            continue
        try:
            hit.click(timeout=2_000)
            return True
        except Exception:  # noqa: BLE001
            continue
    return False


def _collect_response_images(
    page: Any,
    *,
    trigger: Callable[[], None],
    wait_sec: float = 2.5,
) -> list[bytes]:
    """在 ``trigger``（如点刷新）前后监听响应，收集可解码的图片 bytes。"""
    bag: list[bytes] = []

    def on_response(resp: Any) -> None:
        try:
            url = str(getattr(resp, "url", "") or "")
            ctype = ""
            try:
                ctype = str((resp.headers or {}).get("content-type") or "").lower()
            except Exception:  # noqa: BLE001
                ctype = ""
            body: bytes | None = None
            if url.startswith("data:image"):
                # data-URL：影刀从 response.url 取 base64
                raw = url.split(",", 1)[-1] if "," in url else ""
                if raw:
                    body = base64.b64decode(raw)
            elif "image" in ctype or url.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                try:
                    body = resp.body()
                except Exception:  # noqa: BLE001
                    body = None
            if body and _image_height(body) is not None:
                bag.append(body)
        except Exception:  # noqa: BLE001
            return

    page.on("response", on_response)
    try:
        trigger()
        page.wait_for_timeout(int(max(0.3, wait_sec) * 1000))
    finally:
        try:
            page.remove_listener("response", on_response)
        except Exception:  # noqa: BLE001
            pass
    return bag


def _pick_tip_and_bg(images: list[bytes]) -> tuple[bytes | None, bytes | None]:
    tip: bytes | None = None
    bg: bytes | None = None
    for data in images:
        h = _image_height(data)
        if tip is None and _h_match(h, _TIP_H):
            tip = data
        elif bg is None and _h_match(h, _BG_H):
            bg = data
        if tip is not None and bg is not None:
            break
    return tip, bg


def _panel_css_width(page: Any) -> float:
    panel = _pick_panel(page)
    if panel is not None:
        try:
            box = panel.bounding_box()
            if box and float(box.get("width") or 0) > 40:
                return float(box["width"])
        except Exception:  # noqa: BLE001
            pass
    drag = _pick_drag(page)
    if drag is not None:
        try:
            # 轨道通常比手柄宽很多；退而用面板默认 320
            box = drag.bounding_box()
            _ = box
        except Exception:  # noqa: BLE001
            pass
    return _NATIVE_BG_W


def _drag_to_track_end(page: Any) -> bool:
    """无拼图纯 NC：慢速把手柄拖到轨道右端（不调云码）。

    速度：``steps≈78`` + 按下静置 ``320ms``，全程约 2.5–3.5s，避免瞬移。
    过冲：``overshoot_px=0``，纯「拖到最右」过冲回拉极易失败。
    """
    log = get_logger("tmall.browser.slider_captcha")
    drag = _pick_drag(page)
    track = _pick_track(page)
    if drag is None:
        return False
    try:
        dbox = drag.bounding_box()
        if not dbox:
            return False
        track_w = float(dbox["width"])
        if track is not None:
            tbox = track.bounding_box()
            if tbox and float(tbox.get("width") or 0) > track_w:
                track_w = float(tbox["width"])
        # 留 2px 余量贴右端；过小会被风控当未完成。
        dx = max(48.0, track_w - float(dbox["width"]) - 2.0)
        log.info(
            "步骤:纯NC慢速拖到底 dx=%.1f track_w=%.1f btn_w=%.1f steps=%s hold_ms=%s",
            dx,
            track_w,
            float(dbox["width"]),
            _NC_DRAG_STEPS,
            _NC_DRAG_HOLD_MS,
        )
        human_drag(
            page,
            drag,
            dx,
            0.0,
            steps=_NC_DRAG_STEPS,
            hold_ms=_NC_DRAG_HOLD_MS,
            overshoot_px=0.0,
        )
        page.wait_for_timeout(_NC_DRAG_SETTLE_MS)
        if _nc_already_passed(page):
            return True
        # 通过后文案偶发延迟；手柄消失或不可再操作也算成功。
        return not captcha_hint_visible(page)
    except Exception as exc:  # noqa: BLE001
        log.warning("步骤:纯NC拖动失败 err=%s", type(exc).__name__)
        return False


def _recognize_distance(client: JfbymClient, image: bytes) -> float:
    text = client.recognize(image, type_id=ALI_SLIDER_TYPE)
    try:
        return float(str(text).strip())
    except (TypeError, ValueError) as exc:
        raise TmallSliderError(f"云码 20226 距离不是数值: {text!r}") from exc


def _screenshot_panel_png(page: Any) -> bytes | None:
    panel = _pick_panel(page)
    if panel is None:
        return None
    try:
        return bytes(panel.screenshot(type="png"))
    except Exception:  # noqa: BLE001
        return None


def solve_ali_slider_with_jfbym(
    page: Any,
    *,
    client: JfbymClient | None = None,
    retry: int | None = None,
) -> bool:
    """阿里拼图 / NC 滑块：云码 20226 + human_drag。成功返回 True。"""
    log = get_logger("tmall.browser.slider_captcha")
    jfbym = client or JfbymClient()
    if not getattr(jfbym, "token_configured", True):
        raise TmallSliderError("未配置 JFBYM_TOKEN，无法云码过阿里滑块")

    attempts = retry
    if attempts is None:
        attempts = int(os.getenv("TMALL_SLIDER_RETRY", "5") or "5")
    attempts = max(1, int(attempts))

    for i in range(attempts):
        log.info("步骤:阿里滑块处理 attempt=%s/%s", i + 1, attempts)
        if not captcha_hint_visible(page):
            return True
        if _nc_already_passed(page):
            return True

        # 「向右滑动验证」：先慢速拖到底，失败再走拼图云码。
        if _looks_like_pure_nc(page):
            log.info("步骤:识别为纯NC轨道，优先慢速拖到底")
            if _drag_to_track_end(page):
                return True
            # 拖完仍在：刷新后再试一次纯轨道，再进入云码分支。
            if i == 0:
                _click_refresh(page)
                page.wait_for_timeout(600)
                if _drag_to_track_end(page):
                    return True

        images: list[bytes] = []

        def _refresh() -> None:
            if not _click_refresh(page):
                # 首次可能无需刷新，空触发仍可抓到已加载图
                page.wait_for_timeout(200)

        try:
            images = _collect_response_images(page, trigger=_refresh, wait_sec=2.5)
        except Exception as exc:  # noqa: BLE001
            log.warning("步骤:监听滑块图片失败 err=%s", type(exc).__name__)

        tip, bg = _pick_tip_and_bg(images)
        image_for_api: bytes | None = None
        via = ""

        if tip is not None and bg is not None:
            image_for_api = join_tip_and_background(tip, bg)
            via = "network-tip+bg"
        elif bg is not None and tip is None:
            # 只有底图时仍可试单图；多数情况不如拼接稳
            image_for_api = bg
            via = "network-bg"
        else:
            shot = _screenshot_panel_png(page)
            if shot:
                image_for_api = shot
                via = "screenshot-panel"

        drag = _pick_drag(page)
        if image_for_api is None:
            # 无拼图图：再试纯轨道拖到底
            log.info("步骤:未拿到拼图图，尝试纯 NC 拖到底")
            if _drag_to_track_end(page):
                return True
            continue

        if drag is None:
            log.warning("步骤:未找到拖动手柄 via=%s", via)
            continue

        try:
            raw_dist = _recognize_distance(jfbym, image_for_api)
        except (JfbymError, TmallSliderError) as exc:
            log.warning("步骤:云码识别失败 via=%s err=%s", via, exc)
            continue

        bg_css_w = _panel_css_width(page)
        dx = distance_to_drag_px(raw_dist, background_css_width=bg_css_w)
        log.info(
            "步骤:云码距离 raw=%.1f bg_css_w=%.1f dx=%.1f via=%s",
            raw_dist,
            bg_css_w,
            dx,
            via,
        )
        if dx <= 1:
            log.warning("步骤:换算拖距过小，跳过本次拖动")
            continue

        try:
            # 拼图也放慢：步数/静置加长，过冲略减，降低「甩得太快」拒识。
            human_drag(
                page,
                drag,
                float(dx),
                0.0,
                steps=max(56, _NC_DRAG_STEPS - 10),
                hold_ms=_NC_DRAG_HOLD_MS,
                overshoot_ratio=0.03,
            )
        except SliderCaptchaError as exc:
            log.warning("步骤:拖动失败 err=%s", exc)
            continue

        page.wait_for_timeout(_NC_DRAG_SETTLE_MS)
        if _nc_already_passed(page) or not captcha_hint_visible(page):
            log.info("步骤:阿里滑块已过 via=%s attempt=%s", via, i + 1)
            return True

    return False


def solve_tencent_branch(page: Any) -> bool:
    """腾讯天御 iframe：复用公共 ``solve_tencent_slider_with_jfbym``。"""
    log = get_logger("tmall.browser.slider_captcha")
    from common.captcha import solve_tencent_slider_with_jfbym

    iframe = "#tcaptcha_iframe_dy"
    try:
        if page.locator("#tcaptcha_iframe").first.is_visible():
            iframe = "#tcaptcha_iframe"
    except Exception:  # noqa: BLE001
        pass
    try:
        result = solve_tencent_slider_with_jfbym(page, iframe_selector=iframe, retry=5)
        log.info("步骤:腾讯滑块云码结果 %s", result)
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("步骤:腾讯滑块云码失败 err=%s", exc)
        return False


def ensure_login_no_captcha(
    page: Any,
    *,
    stage: str = "",
    wait_appear_sec: float | None = None,
) -> None:
    """登录流程人机门：滑块**可选**——短等可操作人机，没有则立刻继续接码。

    ``wait_appear_sec``：发码/点登录后滑块可能延迟弹出。
    默认读 ``TMALL_SLIDER_WAIT_SEC``（缺省 **2**）；无拖动手柄/拼图时不阻塞。
    仅在明确可操作人机且云码失败、控件仍在时才抛错。
    """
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

    log.info("步骤:%s 检测到可操作人机，尝试云码自动过", label)

    if _tencent_iframe_visible(page):
        if solve_tencent_branch(page):
            return
        if captcha_actionable(page):
            raise TmallSliderError(f"{label}：腾讯滑块云码处理失败，请人工完成后再重试")
        log.warning("步骤:%s 腾讯滑块处理未确认成功但控件已消失，继续", label)
        return

    if solve_ali_slider_with_jfbym(page):
        return
    if captcha_actionable(page):
        raise TmallSliderError(f"{label}：阿里滑块云码处理失败，请人工完成后再重试")
    log.warning("步骤:%s 阿里滑块处理未确认成功但控件已消失，继续", label)
