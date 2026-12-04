# -*- coding: utf-8 -*-
"""腾讯天御 / tcaptcha 滑块封装。

典型 DOM（影刀 selectorsV2 / 蜂鸟登录）
--------------------------------------
- 外层：``#tcaptcha_iframe_dy``（源 ``turing.captcha.qcloud.com``）
- 背景：``#slideBg``（``background-image`` 为缺口大图；元素截图会叠滑条/拼图层）
- 拼图浮层：约 60×60 的 ``div.tc-fg-item``（``#slideBlock`` 常常不存在）
- 拖动条：``.tc-slider-normal`` / 带「拖动下方滑块」的 ``tc-fg-item``

两种过码
--------
1. ``solve_tencent_double_slider``：本地 OpenCV 边缘匹配（不接打码）
2. ``solve_tencent_slider_with_jfbym``：**可复用**；云码路径**对齐抖店**双缺口：
   官方双图 ``22222``（拼图块 + 还原背景）→ 失败再单图 ``20225``（不传 extra）
   + 本地多峰纠偏 → ``human_drag``

蜂鸟登录换票、其它带腾讯滑块的页面均可直接调第 2 种。
"""

from __future__ import annotations

# os：读可选 FNYUNHAO_/通用环境覆盖（type / 开关）。
import os

# re：从 background-image 抠 url(...)
import re

# time：等 iframe / 结算 / 刷新。
import time

# typing：page 标注；should_abort 回调。
from typing import Any, Callable

# cv2：干净底图缩放到显示尺寸。
import cv2

from common.runlog import get_logger

from .slider_double import (
    SliderCaptchaError,
    _decode_image,
    drag_dx_by_centers,
    find_gap_box,
    human_drag,
    solve_double_slider,
)

__all__ = [
    "solve_tencent_double_slider",
    "solve_tencent_slider_with_jfbym",
]

# 只认真正轨道按钮。勿用 aria-label「拖动…」——60×60 拼图浮层也带同一文案，
# 会误拖浮层导致 piece_left 不动或乱飞。
_DRAG_SELS = (
    ".tc-slider-normal",
    "#tcaptcha_drag_thumb",
    ".tc-slider-normal-btn",
)


def _find_captcha_frame(page: Any) -> Any | None:
    """按 URL 找腾讯验证码 Frame；尚未加载则 ``None``。"""
    for f in list(getattr(page, "frames", []) or []):
        u = str(getattr(f, "url", "") or "")
        if (
            "turing.captcha" in u
            or "captcha.gtimg" in u
            or "captcha.qcloud" in u
            or "turing" in u
        ):
            return f
    return None


def _as_playwright_frame(page: Any, iframe_selector: str) -> Any:
    """拿到可 evaluate 的 Frame；找不到则抛错。"""
    frame = _find_captcha_frame(page)
    if frame is not None:
        return frame
    time.sleep(0.3)
    frame = _find_captcha_frame(page)
    if frame is not None:
        return frame
    raise SliderCaptchaError(f"无 captcha Frame（selector={iframe_selector}）")


def _wait_tcaptcha_ready(
    page: Any,
    *,
    iframe_selector: str,
    wait_sec: float,
) -> tuple[Any, Any]:
    """等到可 evaluate 的 captcha Frame + 可见 ``#slideBg``。

    :return: ``(frame, frame_locator)``
    """
    deadline = time.time() + max(1.0, float(wait_sec))
    last_err = ""
    while time.time() < deadline:
        try:
            # DOM iframe 可能先于 Frame.url 就绪；两边都轮询
            loc = page.locator(iframe_selector)
            if loc.count() == 0:
                # 兼容无 _dy 后缀
                loc = page.locator("#tcaptcha_iframe, iframe[id*='tcaptcha']")
            frame = _find_captcha_frame(page)
            if frame is None and loc.count() > 0:
                try:
                    frame = _as_playwright_frame(page, iframe_selector)
                except SliderCaptchaError as exc:
                    last_err = str(exc)
                    time.sleep(0.25)
                    continue
            if frame is None:
                time.sleep(0.25)
                continue
            # frame_locator：优先用户选择器，否则通用 tcaptcha iframe
            try:
                if page.locator(iframe_selector).count() > 0:
                    frame_loc = page.frame_locator(iframe_selector)
                else:
                    frame_loc = page.frame_locator(
                        "#tcaptcha_iframe_dy, #tcaptcha_iframe, iframe[id*='tcaptcha']"
                    )
            except Exception:
                frame_loc = page.frame_locator(iframe_selector)
            bg = frame_loc.locator("#slideBg").first
            try:
                if bg.is_visible():
                    return frame, frame_loc
            except Exception:
                pass
            try:
                bg.wait_for(state="visible", timeout=800)
                return frame, frame_loc
            except Exception as exc:
                last_err = str(exc)
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)
        time.sleep(0.25)
    raise SliderCaptchaError(
        f"等待腾讯验证码超时（{wait_sec}s）selector={iframe_selector} last={last_err or '-'}"
    )


def _bg_fingerprint(frame: Any) -> str:
    """当前 ``#slideBg`` 题面指纹（background-image URL / 尺寸），用于检测自动换题。"""
    try:
        info = frame.evaluate(
            """() => {
              const bg = document.querySelector('#slideBg');
              if (!bg) return '';
              const cs = getComputedStyle(bg);
              return (cs.backgroundImage || '') + '|' + bg.offsetWidth + 'x' + bg.offsetHeight;
            }"""
        )
        return str(info or "")
    except Exception:
        return ""


def _click_tcaptcha_reload(frame: Any) -> None:
    """点腾讯验证码刷新。"""
    try:
        frame.evaluate(
            """() => {
          const el = document.querySelector('.tcaptcha-embed-contrl.show-reload')
            || document.querySelector('.show-reload')
            || document.querySelector('.tc-action-icon');
          if (el) el.click();
        }"""
        )
        time.sleep(1.2)
    except Exception:
        pass


def _wait_bg_changed_or_stable(
    frame: Any,
    *,
    previous: str,
    timeout_sec: float = 2.5,
) -> str:
    """等到题面相对 ``previous`` 变化，或超时返回当前指纹。"""
    deadline = time.time() + max(0.3, float(timeout_sec))
    last = _bg_fingerprint(frame)
    while time.time() < deadline:
        cur = _bg_fingerprint(frame)
        if cur and cur != previous:
            time.sleep(0.35)  # 换题动画后再取
            return _bg_fingerprint(frame) or cur
        last = cur or last
        time.sleep(0.12)
    return last


def _pause_before_retry(*, attempt_index: int, wait_sec: float = 2.0) -> None:
    """失败后、进入下一轮前等待。首轮 ``attempt_index==0`` 不等。"""
    if int(attempt_index) <= 0:
        return
    log = get_logger("common.captcha")
    sec = max(0.0, float(wait_sec))
    log.info("步骤:失败后等待 %.1fs 再重试 attempt=%s", sec, int(attempt_index) + 1)
    time.sleep(sec)


def _reload_only_if_same_puzzle(frame: Any, *, fingerprint_before_drag: str) -> str:
    """拖错后**只等题面自换**，不点刷新按钮、不刷新页面。

    腾讯双缺口失败后会自己换图；再点刷新会叠成「两次刷新」。下一轮直接重新取图
    识别并提交即可。本函数只等到指纹变化或超时，便于下一轮对准新题。

    :return: 进入下一轮前的题面指纹
    """
    log = get_logger("common.captcha")
    waited = _wait_bg_changed_or_stable(
        frame,
        previous=fingerprint_before_drag,
        timeout_sec=2.5,
    )
    now = _bg_fingerprint(frame) or waited
    if fingerprint_before_drag and now and now != fingerprint_before_drag:
        log.info("步骤:题面已自动换新，准备重试")
    else:
        log.info("步骤:等待自动换题结束（不点刷新），准备重试")
    return now


def _piece_left(frame: Any) -> float:
    try:
        return float(
            frame.evaluate(
                """() => {
              const p = [...document.querySelectorAll('.tc-fg-item')].find(
                el => el.offsetWidth>=40 && el.offsetWidth<=90
                  && el.offsetHeight>=40 && el.offsetHeight<=90
              );
              return p ? p.offsetLeft : -1;
            }"""
            )
        )
    except Exception:
        return -1.0


def _thumb_left(frame: Any) -> float:
    """轨道按钮 left；拼图浮层读不到时用它判断是否真的拖动了。"""
    try:
        return float(
            frame.evaluate(
                """() => {
              const t = document.querySelector('.tc-slider-normal')
                || document.querySelector('#tcaptcha_drag_thumb')
                || document.querySelector('.tc-slider-normal-btn');
              return t ? t.offsetLeft : -1;
            }"""
            )
        )
    except Exception:
        return -1.0


def _drag_moved(before_piece: float, after_piece: float, before_thumb: float, after_thumb: float) -> bool:
    """拼图或轨道任一明显位移即视为拖动生效。"""
    if before_piece >= 0 and after_piece >= 0 and abs(after_piece - before_piece) >= 8:
        return True
    if before_thumb >= 0 and after_thumb >= 0 and abs(after_thumb - before_thumb) >= 8:
        return True
    return False


def _iframe_gone(page: Any, iframe_selector: str) -> bool:
    """腾讯验证码 iframe 已关闭/不可见。"""
    sels = (
        iframe_selector,
        "#tcaptcha_iframe_dy",
        "#tcaptcha_iframe",
        "iframe[id*='tcaptcha']",
    )
    for sel in sels:
        try:
            loc = page.locator(sel)
            if loc.count() > 0 and loc.first.is_visible():
                return False
        except Exception:
            continue
    # 再看 Frame URL
    try:
        if _find_captcha_frame(page) is not None:
            return False
    except Exception:
        pass
    return True


def _stop_if_captcha_done(
    page: Any,
    iframe_selector: str,
    *,
    should_abort: Callable[[], bool] | None,
    last: dict[str, Any],
    via: str,
) -> dict[str, Any] | None:
    """已过码 / 调用方 abort → 立刻停手，禁止继续拖/刷。

    取舍
    ----
    - 有 ``should_abort`` 时**只听调用方**（蜂鸟会区分「尚未弹出」vs「出现过再关」+ getCode）。
    - 无 ``should_abort`` 时，才用 iframe 不可见作为过码信号（本地单测 / 无监听场景）。

    :return: 非 None 表示应直接 ``return`` 该结果；None 表示继续重试。
    """
    log = get_logger("common.captcha")
    if should_abort is not None:
        try:
            if bool(should_abort()):
                log.info(
                    "步骤:调用方中止滑块（getCode 已到或滑块曾现后关闭），停止 via=%s",
                    via,
                )
                out = dict(last) if last else {}
                out.update({"ok": True, "stopped": "abort", "via": via})
                return out
        except Exception:
            pass
        return None
    if _iframe_gone(page, iframe_selector):
        log.info("步骤:腾讯滑块已过（iframe 关闭），停止后续操作 via=%s", via)
        out = dict(last) if last else {}
        out.update({"ok": True, "stopped": "iframe_gone", "via": via})
        return out
    return None


def _read_bg_meta(frame: Any) -> dict[str, Any]:
    info = frame.evaluate(
        """() => {
      const bg = document.querySelector('#slideBg');
      if (!bg) return null;
      const cs = getComputedStyle(bg);
      const piece = [...document.querySelectorAll('.tc-fg-item')].find(
        el => el.offsetWidth >= 40 && el.offsetWidth <= 90
          && el.offsetHeight >= 40 && el.offsetHeight <= 90
      );
      const thumb = document.querySelector('.tc-slider-normal')
        || document.querySelector('#tcaptcha_drag_thumb');
      return {
        bgImage: cs.backgroundImage || '',
        bgW: bg.offsetWidth,
        bgH: bg.offsetHeight,
        piece: piece && {
          l: piece.offsetLeft, t: piece.offsetTop,
          w: piece.offsetWidth, h: piece.offsetHeight
        },
        thumb: thumb && {
          l: thumb.offsetLeft, t: thumb.offsetTop,
          w: thumb.offsetWidth, h: thumb.offsetHeight
        }
      };
    }"""
    )
    if not info:
        raise SliderCaptchaError("无法读取 #slideBg")
    return info


def _png_from_ndarray(img: Any) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise SliderCaptchaError("PNG 编码失败")
    return buf.tobytes()


def _png_width(data: bytes) -> float:
    """读 PNG IHDR 宽；失败返回 0。"""
    try:
        if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
            import struct

            return float(struct.unpack(">I", data[16:20])[0])
    except Exception:
        pass
    return 0.0


def _fetch_piece_png(frame_loc: Any) -> bytes:
    """截腾讯拼图块（约 40～90px 的 ``tc-fg-item``），供云码 ``slide_image``。"""
    from .slider_double import _screenshot_bytes

    items = frame_loc.locator("div.tc-fg-item")
    try:
        n = min(int(items.count()), 8)
    except Exception:
        n = 0
    for i in range(n):
        el = items.nth(i)
        try:
            box = el.bounding_box()
            if not box:
                continue
            if 40 <= box["width"] <= 90 and 40 <= box["height"] <= 90:
                png, _w, _h = _screenshot_bytes(el)
                if png:
                    return png
        except Exception:
            continue
    return b""


def _disambiguate_jfbym_dx(
    image_bytes: bytes,
    jfbym_dx_img: float,
    *,
    img_width: float,
) -> tuple[float, str]:
    """双缺口干扰口纠偏（与抖店 ``human_gate._disambiguate_drag_distance`` 同策略）。

    云码单值偶发咬中间干扰口；本地 ``find_gap_box`` 主峰通常是真缺口。
    差超过约 12% 图宽且本地置信够高时，以本地覆盖云码。
    """
    jdx = float(jfbym_dx_img)
    try:
        box = find_gap_box(image_bytes)
    except Exception:
        return jdx, "jfbym"
    local_dx = float(box.get("dx") or 0)
    score = float(box.get("score") or 0)
    method = str(box.get("method") or "")
    if local_dx <= 0 or method != "edge_match" or score < 0.32:
        return jdx, "jfbym"
    thresh = max(28.0, float(img_width) * 0.12) if img_width > 0 else 28.0
    if abs(local_dx - jdx) < thresh:
        return jdx, "jfbym"
    return local_dx, f"local_edge(score={score:.2f},jfbym={jdx:.1f})"


def _fetch_clean_bg_display(
    frame: Any,
    *,
    page: Any | None = None,
    bg_locator: Any | None = None,
) -> tuple[bytes, int, int, dict[str, float]]:
    """得到显示尺寸的干净底图。

    优先级
    ------
    1. **直接截 ``#slideBg`` 元素**（对齐 xpath
       ``/html/body/div/div[3]/div[2]/div[1]/div[2]/div``）。
       拼图块是兄弟节点不是子节点，元素截图不会叠块，也**不必**藏块，避免闪一下。
       禁止整页 ``page.screenshot`` 无 clip。
    2. ``fetch(background-image url)`` 缩放到 ``offsetWidth``（CDN 原图兜底）
    """
    from .slider_double import _screenshot_bytes

    info = _read_bg_meta(frame)
    disp_w = int(info["bgW"] or 0)
    box_h = int(info["bgH"] or 0)
    if disp_w < 20:
        raise SliderCaptchaError(f"#slideBg 宽度异常: {disp_w}")

    meta = {
        "piece_left": float((info.get("piece") or {}).get("l") or 0),
        "piece_top": float((info.get("piece") or {}).get("t") or 0),
        "piece_w": float((info.get("piece") or {}).get("w") or 0),
        "piece_h": float((info.get("piece") or {}).get("h") or 0),
        "bg_box_h": float(box_h or 0),
        "nat_w": 0.0,
        "nat_h": 0.0,
        "source": "element_slideBg",
    }

    # —— 优先：只截 #slideBg 元素（用户指定区域；非整屏）——
    loc = bg_locator
    if loc is None and page is not None:
        # frame 上无 locator 时，由调用方传入；此处尽量自建
        try:
            loc = frame.locator("#slideBg").first  # type: ignore[attr-defined]
        except Exception:
            loc = None
    if loc is not None:
        try:
            png, css_w, css_h = _screenshot_bytes(loc)
            if png and css_w >= 20:
                img = _decode_image(png)
                meta["nat_w"] = float(img.shape[1])
                meta["nat_h"] = float(img.shape[0])
                meta["source"] = "element_slideBg"
                # 提交图已是元素位图；CSS 宽用实测，高用图高/元素高
                out_w = int(css_w) if css_w >= 20 else disp_w
                out_h = int(css_h) if css_h >= 20 else int(img.shape[0])
                # 若设备像素与 CSS 不一致，缩到 CSS 宽便于 dx 对齐
                if img.shape[1] > 0 and abs(img.shape[1] - out_w) > 1:
                    scale_h = max(1, int(round(img.shape[0] * out_w / img.shape[1])))
                    img = cv2.resize(
                        img, (out_w, scale_h), interpolation=cv2.INTER_AREA
                    )
                    out_h = scale_h
                    meta["nat_w"] = float(out_w)
                    meta["nat_h"] = float(out_h)
                    png = _png_from_ndarray(img)
                return png, out_w, out_h, meta
        except Exception:
            pass

    # —— 回退：fetch CDN 原图 ——
    meta["source"] = "fetch"
    m = re.search(r"""url\(["']?(.*?)["']?\)""", info.get("bgImage") or "")
    url = (m.group(1) if m else "").strip()
    data = b""
    if url.startswith("http"):
        try:
            raw_list = frame.evaluate(
                """async (u) => {
                  const r = await fetch(u, {credentials: 'include'});
                  if (!r.ok) throw new Error('fetch bg ' + r.status);
                  const buf = await r.arrayBuffer();
                  return Array.from(new Uint8Array(buf));
                }""",
                url,
            )
            data = bytes(raw_list)
        except Exception:
            data = b""
            if page is not None:
                try:
                    resp = page.request.get(url)
                    if resp.ok:
                        data = resp.body()
                except Exception:
                    data = b""
    elif url.startswith("data:"):
        import base64

        data = base64.b64decode(url.split(",", 1)[1])

    if data:
        img = _decode_image(data)
        nat_h, nat_w = img.shape[:2]
        meta["nat_w"] = float(nat_w)
        meta["nat_h"] = float(nat_h)
        disp_h = max(1, int(round(nat_h * disp_w / nat_w)))
        resized = cv2.resize(img, (disp_w, disp_h), interpolation=cv2.INTER_AREA)
        return _png_from_ndarray(resized), disp_w, disp_h, meta

    raise SliderCaptchaError(
        "无法取得 #slideBg 图：元素截图与 background-image fetch 均失败"
    )


def _pick_drag(frame_locator: Any) -> Any:
    for sel in _DRAG_SELS:
        cand = frame_locator.locator(sel)
        try:
            if cand.count() > 0 and cand.first.is_visible():
                return cand.first, sel
        except Exception:
            continue
    # 尺寸像滑块按钮的 fg-item
    items = frame_locator.locator("div.tc-fg-item")
    for i in range(min(items.count(), 6)):
        el = items.nth(i)
        try:
            box = el.bounding_box()
            if not box:
                continue
            if 40 <= box["width"] <= 90 and 20 <= box["height"] <= 50:
                return el, f"div.tc-fg-item[{i}]"
        except Exception:
            continue
    raise SliderCaptchaError("未找到拖动条")


def solve_tencent_double_slider(
    page: Any,
    *,
    iframe_selector: str = "#tcaptcha_iframe_dy",
    background_selector: str = "#slideBg",
    retry: int = 5,
    wait_iframe_sec: float = 8.0,
    offset: float = 0.0,
    should_abort: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """在页面上尝试过腾讯双缺口滑块（干净底图 + 边缘匹配）。

    ``should_abort``：每轮开始/拖后检查；为 True 或 iframe 已关则立刻返回，
    避免 getCode 已成功后还在刷新/拖动。
    """
    _ = background_selector  # 保留参数兼容；实际读 CSS background-image
    log = get_logger("common.captcha")

    # 等 iframe 出现
    deadline = time.time() + max(1.0, wait_iframe_sec)
    while time.time() < deadline:
        loc = page.locator(iframe_selector)
        if loc.count() > 0 and loc.first.is_visible():
            break
        time.sleep(0.25)
    else:
        raise SliderCaptchaError(f"未出现腾讯验证码 iframe: {iframe_selector}")

    frame = _as_playwright_frame(page, iframe_selector)
    frame_loc = page.frame_locator(iframe_selector)

    drag, drag_sel = _pick_drag(frame_loc)
    log.info("步骤:腾讯滑块拖动条 selector=%s", drag_sel)

    last: dict[str, Any] = {}
    attempts = max(1, int(retry))

    bg_loc = frame_loc.locator("#slideBg").first
    try:
        bg_loc.wait_for(state="visible", timeout=10_000)
    except Exception as exc:
        raise SliderCaptchaError("未找到可见 #slideBg") from exc

    for i in range(attempts):
        _pause_before_retry(attempt_index=i, wait_sec=2.0)
        done = _stop_if_captcha_done(
            page,
            iframe_selector,
            should_abort=should_abort,
            last=last,
            via="local_edge",
        )
        if done is not None:
            return done
        # 每次重试重新拉底图（失败后题面会刷新）
        try:
            frame = _as_playwright_frame(page, iframe_selector)
            png, disp_w, disp_h, meta = _fetch_clean_bg_display(
                frame, page=page, bg_locator=bg_loc
            )
        except SliderCaptchaError:
            raise
        except Exception as exc:
            raise SliderCaptchaError(f"拉取干净底图失败: {exc}") from exc

        box = find_gap_box(png, left_ignore_ratio=0.12)
        gap_x = int(box["x"])
        gap_w = float(box.get("w") or 0)
        # 浮层相对 #slideBg 左边缘的起始 left / 宽度（优先 DOM）
        start_offset = float(meta.get("piece_left") or 0)
        piece_w = float(meta.get("piece_w") or 0)
        if start_offset <= 1 and box.get("piece_x") is not None:
            start_offset = float(box["piece_x"])
        if piece_w <= 1:
            piece_w = float(box.get("w") or gap_w or 0)
        if start_offset <= 1 or piece_w <= 1:
            try:
                geo = frame.evaluate(
                    """() => {
                      const p = [...document.querySelectorAll('.tc-fg-item')].find(
                        el => el.offsetWidth>=40 && el.offsetWidth<=90
                          && el.offsetHeight>=40 && el.offsetHeight<=90
                      );
                      if (p) return {l: p.offsetLeft, w: p.offsetWidth};
                      const t = document.querySelector('.tc-slider-normal');
                      return t ? {l: t.offsetLeft, w: t.offsetWidth} : null;
                    }"""
                )
                if geo:
                    if start_offset <= 1:
                        start_offset = float(geo.get("l") or 0)
                    if piece_w <= 1:
                        piece_w = float(geo.get("w") or 0)
            except Exception:
                pass

        # 中心 → 中心：dx = gap_center_x - piece_center_x
        dx_img = drag_dx_by_centers(
            float(gap_x),
            float(start_offset),
            gap_w=gap_w,
            piece_w=piece_w,
        )
        dx = float(dx_img) + float(offset)
        gap_cx = float(gap_x) + (gap_w / 2.0 if gap_w > 1 else 0.0)
        piece_cx = float(start_offset) + (piece_w / 2.0 if piece_w > 1 else 0.0)

        last = {
            "dx": dx,
            "dy": 0.0,
            "gap_x_img": gap_x,
            "gap_w": gap_w,
            "gap_cx": gap_cx,
            "dx_img": dx_img,
            "start_offset": start_offset,
            "piece_left": start_offset,
            "piece_w": piece_w,
            "piece_cx": piece_cx,
            "disp_w": disp_w,
            "disp_h": disp_h,
            "score": float(box.get("score") or 0),
            "mode": str(box.get("method") or "gap"),
            "edge_src": box.get("edge_src"),
            "attempt": i + 1,
        }
        log.info(
            "步骤:腾讯滑块识别 gap_cx=%.1f piece_cx=%.1f dx=%.1f score=%.3f method=%s src=%s attempt=%s",
            gap_cx,
            piece_cx,
            dx,
            last["score"],
            last["mode"],
            meta.get("source"),
            i + 1,
        )
        if dx < 20 or dx > disp_w * 0.95:
            log.warning("步骤:dx 异常，跳过本次拖动 dx=%.1f", dx)
            time.sleep(0.8)
            continue
        # 低置信度宁可不拖，避免把题拖废后一直错位
        if last["score"] < 0.32 and last["mode"] == "edge_match":
            log.warning(
                "步骤:匹配置信度低 score=%.3f，跳过拖动等刷新", last["score"]
            )
            time.sleep(0.9)
            continue

        try:
            page.bring_to_front()
        except Exception:
            pass

        def _piece_left() -> float:
            try:
                return float(
                    frame.evaluate(
                        """() => {
                      const p = [...document.querySelectorAll('.tc-fg-item')].find(
                        el => el.offsetWidth>=40 && el.offsetWidth<=90
                          && el.offsetHeight>=40 && el.offsetHeight<=90
                      );
                      return p ? p.offsetLeft : -1;
                    }"""
                    )
                )
            except Exception:
                return -1.0

        before_l = _piece_left()
        human_drag(page, drag, dx, 0.0)
        time.sleep(0.9)
        after_l = _piece_left()
        moved = after_l >= 0 and before_l >= 0 and abs(after_l - before_l) >= 8
        log.info(
            "步骤:腾讯滑块拖动后 piece_left %.1f→%.1f moved=%s",
            before_l,
            after_l,
            moved,
        )
        done = _stop_if_captcha_done(
            page,
            iframe_selector,
            should_abort=should_abort,
            last=last,
            via="local_edge",
        )
        if done is not None:
            return done
        fp_before = _bg_fingerprint(frame)
        if not moved:
            log.warning("步骤:拖动未产生位移")
            _reload_only_if_same_puzzle(frame, fingerprint_before_drag=fp_before)
            try:
                drag, drag_sel = _pick_drag(frame_loc)
            except SliderCaptchaError:
                pass
            continue

        # 成功：iframe 消失或背景不可见
        try:
            outer = page.locator(iframe_selector)
            if outer.count() == 0 or not outer.first.is_visible():
                log.info("步骤:腾讯滑块完成（iframe 已关） %s", last)
                return last
        except Exception:
            log.info("步骤:腾讯滑块完成（iframe 检测异常视为过） %s", last)
            return last

        # 已拖动但未过：等自动换题，不点刷新
        log.warning("步骤:已拖动但验证未过 last_dx=%.1f", dx)
        _reload_only_if_same_puzzle(frame, fingerprint_before_drag=fp_before)
        try:
            drag, drag_sel = _pick_drag(frame_loc)
        except SliderCaptchaError:
            log.info("步骤:腾讯滑块完成（拖动条消失） %s", last)
            return last

    # 最后兜底：若还能截到拼图层，试双图匹配（一般不如干净底图）
    log.warning("步骤:干净底图拖动未过，尝试双图兜底 last=%s", last)
    try:
        bg = frame_loc.locator("#slideBg").first
        # 60×60 浮层
        piece = None
        items = frame_loc.locator("div.tc-fg-item")
        for i in range(min(items.count(), 6)):
            el = items.nth(i)
            box = el.bounding_box()
            if box and 40 <= box["width"] <= 90 and 40 <= box["height"] <= 90:
                piece = el
                break
        if piece is None:
            raise SliderCaptchaError(f"干净底图重试 {attempts} 次未通过 last={last}")
        return solve_double_slider(
            page,
            background=bg,
            slider=piece,
            drag_target=drag,
            retry=2,
            offset=offset,
            still_visible=frame_loc.locator("#slideBg"),
            horizontal_only=True,
            settle_sec=1.2,
        )
    except SliderCaptchaError:
        raise SliderCaptchaError(
            f"腾讯滑块重试 {attempts} 次仍未通过 last={last}"
        ) from None


def solve_tencent_slider_with_jfbym(
    page: Any,
    *,
    iframe_selector: str = "#tcaptcha_iframe_dy",
    type_id: str | None = None,
    retry: int = 5,
    wait_iframe_sec: float = 15.0,
    client: Any | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """腾讯滑块：云码过双缺口（可复用；**调用约定对齐抖店 human_gate**）。

    适用
    ----
    蜂鸟登录、其它嵌入 ``turing.captcha`` iframe 的页面。调用方只需传
    Playwright ``page``（已打开验证码或即将弹出）。

    流程（与抖店一致）
    ------------------
    1. 等待 captcha Frame + ``#slideBg``
    2. 取拼图块 ``slide_image`` + 还原背景 ``background_image``
    3. ``recognize_slider_pair_distance``（type ``22222``）
    4. 双图失败 → 单图 ``20225``（**不传 extra**）+ 本地多峰纠偏
    5. 缩放到 CSS 像素后 ``human_drag``；未过则**等自动换题**再重新取图提交（不点刷新）
    6. 每轮检查 iframe 是否已关 / ``should_abort``（如 getCode 已到）→ 立刻停手

    :param type_id: 单图回退 type；默认 ``DOUYIN_SLIDER_DISTANCE``（``20225``）；
        可用 ``CAPTCHA_JFBYM_SLIDER_TYPE`` / ``FNYUNHAO_CAPTCHA_JFBYM_TYPE`` 覆盖
    :param client: 可注入的 ``JfbymClient``（单测 mock）
    :param should_abort: 为 True 时停止重试（蜂鸟侧用于 getCode 已截获）
    :return: 摘要 dict（含 ``dx`` / ``distance`` / ``via`` / ``attempt`` 等）
    :raises SliderCaptchaError: 无码、云码失败、重试耗尽
    """
    log = get_logger("common.captcha")
    from common.jfbym import JfbymClient
    from common.jfbym import types as jfbym_types

    # 单图回退 type（对齐抖店 20225）；双图固定 22222
    single_tid = (
        (type_id or "").strip()
        or (os.getenv("CAPTCHA_JFBYM_SLIDER_TYPE") or "").strip()
        or (os.getenv("FNYUNHAO_CAPTCHA_JFBYM_TYPE") or "").strip()
        or jfbym_types.DOUYIN_SLIDER_DISTANCE
    )
    pair_tid = jfbym_types.SLIDER_GAP_PAIR
    jfbym = client or JfbymClient()
    if not getattr(jfbym, "token_configured", True):
        raise SliderCaptchaError("未配置 JFBYM_TOKEN，无法云码过腾讯滑块")

    frame, frame_loc = _wait_tcaptcha_ready(
        page, iframe_selector=iframe_selector, wait_sec=wait_iframe_sec
    )
    drag, drag_sel = _pick_drag(frame_loc)
    log.info(
        "步骤:腾讯滑块(云码双缺口/对齐抖店) 就绪 drag=%s pair=%s single=%s",
        drag_sel,
        pair_tid,
        single_tid,
    )

    bg_loc = frame_loc.locator("#slideBg").first
    attempts = max(1, int(retry))
    last: dict[str, Any] = {}

    for i in range(attempts):
        _pause_before_retry(attempt_index=i, wait_sec=2.0)
        done = _stop_if_captcha_done(
            page,
            iframe_selector,
            should_abort=should_abort,
            last=last,
            via="jfbym-double",
        )
        if done is not None:
            return done
        try:
            frame = _as_playwright_frame(page, iframe_selector)
            fp_capture = _bg_fingerprint(frame)
            png, disp_w, disp_h, meta = _fetch_clean_bg_display(
                frame, page=page, bg_locator=bg_loc
            )
            slide_png = _fetch_piece_png(frame_loc)
        except SliderCaptchaError:
            raise
        except Exception as exc:
            raise SliderCaptchaError(f"拉取干净底图失败: {exc}") from exc

        distance = 0.0
        dist_via = ""
        img_w = _png_width(png) or float(meta.get("nat_w") or 0) or float(disp_w)

        if slide_png and png:
            try:
                distance = float(
                    jfbym.recognize_slider_pair_distance(
                        slide_image=slide_png,
                        background_image=png,
                        type_id=pair_tid,
                    )
                )
                dist_via = f"pair-{pair_tid}"
                img_w = _png_width(png) or img_w
            except Exception as exc:
                log.warning(
                    "步骤:云码双图识别失败，回退单图 attempt=%s/%s err=%s",
                    i + 1,
                    attempts,
                    exc,
                )

        if not dist_via:
            # 对齐抖店：单图 20225，不要传 extra
            try:
                distance = float(
                    jfbym.recognize_slider_distance(
                        png, type_id=single_tid, extra=None
                    )
                )
            except Exception as exc:
                log.warning(
                    "步骤:云码单图识别失败 attempt=%s/%s err=%s",
                    i + 1,
                    attempts,
                    exc,
                )
                done = _stop_if_captcha_done(
                    page,
                    iframe_selector,
                    should_abort=should_abort,
                    last=last,
                    via="jfbym-double",
                )
                if done is not None:
                    return done
                _reload_only_if_same_puzzle(
                    frame, fingerprint_before_drag=fp_capture
                )
                try:
                    drag, drag_sel = _pick_drag(frame_loc)
                except SliderCaptchaError:
                    pass
                continue
            distance, reason = _disambiguate_jfbym_dx(
                png, distance, img_width=img_w
            )
            dist_via = f"single-{single_tid}/{reason}"

        if img_w > 0 and disp_w > 0 and abs(img_w - float(disp_w)) > 1:
            dist_css = float(distance) * float(disp_w) / img_w
        else:
            dist_css = float(distance)

        # 云码距离即拖距，不加 gap_w
        dx = float(dist_css)

        last = {
            "dx": float(dx),
            "dy": 0.0,
            "distance": float(distance),
            "dist_css": float(dist_css),
            "disp_w": int(disp_w),
            "disp_h": int(disp_h),
            "img_w": float(img_w),
            "via": dist_via,
            "source": meta.get("source"),
            "attempt": i + 1,
            "mode": "jfbym_double",
        }
        log.info(
            "步骤:云码双缺口距离 via=%s distance=%.1f dist_css=%.1f → dx=%.1f css_w=%s attempt=%s",
            dist_via,
            distance,
            dist_css,
            dx,
            disp_w,
            i + 1,
        )
        if dx < 10 or dx > float(disp_w) * 1.2:
            log.warning("步骤:云码距离异常 dx=%.1f，等待自动换题后重试", dx)
            _reload_only_if_same_puzzle(frame, fingerprint_before_drag=fp_capture)
            continue

        # 取图/识别后若腾讯已自动换题，绝不能用旧距离去拖新题
        fp_before_drag = _bg_fingerprint(frame)
        if fp_capture and fp_before_drag and fp_before_drag != fp_capture:
            log.warning("步骤:识别后题面已变，丢弃本次距离并重取图")
            continue

        try:
            page.bring_to_front()
        except Exception:
            pass

        before_p = _piece_left(frame)
        before_t = _thumb_left(frame)
        try:
            # 每次拖前重新取拖动条，避免刷新后句柄失效
            drag, drag_sel = _pick_drag(frame_loc)
            human_drag(page, drag, float(dx), 0.0)
        except Exception as exc:
            log.warning("步骤:云码拖动失败 attempt=%s err=%s", i + 1, exc)
            _reload_only_if_same_puzzle(
                frame, fingerprint_before_drag=fp_before_drag or fp_capture
            )
            continue

        # 结算需要一点时间；piece 读不到时不能立刻判失败
        settled = False
        moved = False
        after_p = before_p
        after_t = before_t
        for _ in range(8):
            time.sleep(0.35)
            if _iframe_gone(page, iframe_selector):
                settled = True
                break
            after_p = _piece_left(frame)
            after_t = _thumb_left(frame)
            moved = _drag_moved(before_p, after_p, before_t, after_t)
            if moved and _iframe_gone(page, iframe_selector):
                settled = True
                break

        log.info(
            "步骤:云码拖动后 piece %.1f→%.1f thumb %.1f→%.1f moved=%s settled=%s",
            before_p,
            after_p,
            before_t,
            after_t,
            moved,
            settled,
        )
        if settled or _iframe_gone(page, iframe_selector):
            log.info("步骤:腾讯滑块云码完成 %s", last)
            return last

        # 拖动条也没了 → 视为过码
        try:
            _pick_drag(frame_loc)
        except SliderCaptchaError:
            log.info("步骤:腾讯滑块云码完成（拖动条消失） %s", last)
            return last

        done = _stop_if_captcha_done(
            page,
            iframe_selector,
            should_abort=should_abort,
            last=last,
            via=str(last.get("via") or "jfbym-double"),
        )
        if done is not None:
            return done
        if not moved:
            log.warning("步骤:拖动未产生位移（piece/thumb 均无变化）")
        else:
            log.warning("步骤:已拖动但验证未过 dx=%.1f", dx)
        # 拖错后等自动换题，不点刷新；下一轮重新取图提交
        _reload_only_if_same_puzzle(
            frame, fingerprint_before_drag=fp_before_drag or fp_capture
        )

    raise SliderCaptchaError(
        f"云码过腾讯滑块重试 {attempts} 次仍未通过 last={last}"
    )
