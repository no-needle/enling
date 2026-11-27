# -*- coding: utf-8 -*-
"""腾讯天御 / tcaptcha 双缺口滑块封装（本地算法，不接打码）。

典型 DOM（影刀 selectorsV2 / 蜂鸟登录）
--------------------------------------
- 外层：``#tcaptcha_iframe_dy``（源 ``turing.captcha.qcloud.com``）
- 背景：``#slideBg``（``background-image`` 为缺口大图；元素截图会叠滑条/拼图层）
- 拼图浮层：约 60×60 的 ``div.tc-fg-item``（``#slideBlock`` 常常不存在）
- 拖动条：``.tc-slider-normal`` / 带「拖动下方滑块」的 ``tc-fg-item``

流程
----
1. 从 ``#slideBg`` 的 CSS ``background-image`` **拉干净底图**（避免元素截图叠层）
2. 缩放到显示宽度后 ``find_gap_box``（边缘匹配）得到缺口框 ``(gap_x, gap_w)``
3. 读拼图浮层 ``offsetLeft/offsetWidth``（相对背景左边缘有起始边距，常见 20~30px）
4. **中心对齐**拖动：
   ``dx = (gap_x + gap_w/2) - (piece_left + piece_w/2)``
5. 拖 ``.tc-slider-normal``；失败则刷新后再试
"""

from __future__ import annotations

# re：从 background-image 抠 url(...)
import re

# time：等 iframe / 结算 / 刷新。
import time

# typing：page 标注。
from typing import Any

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

__all__ = ["solve_tencent_double_slider"]

# 只认真正轨道按钮。勿用 aria-label「拖动…」——60×60 拼图浮层也带同一文案，
# 会误拖浮层导致 piece_left 不动或乱飞。
_DRAG_SELS = (
    ".tc-slider-normal",
    "#tcaptcha_drag_thumb",
    ".tc-slider-normal-btn",
)


def _as_playwright_frame(page: Any, iframe_selector: str) -> Any:
    """拿到可 evaluate 的 Frame；找不到则抛错。"""
    for f in page.frames:
        u = f.url or ""
        if "turing.captcha" in u or "captcha.gtimg" in u or "captcha.qcloud" in u:
            return f
    # 再等一小会
    time.sleep(0.3)
    for f in page.frames:
        u = f.url or ""
        if "turing" in u or "captcha" in u:
            return f
    raise SliderCaptchaError(f"无 captcha Frame（selector={iframe_selector}）")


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


def _fetch_clean_bg_display(
    frame: Any,
    *,
    page: Any | None = None,
    bg_locator: Any | None = None,
) -> tuple[bytes, int, int, dict[str, float]]:
    """得到显示尺寸的干净底图。

    优先级
    ------
    1. ``fetch(background-image url)`` 后缩放到 ``offsetWidth``
    2. 临时隐藏 ``.tc-fg-item`` 再截 ``#slideBg``，并按 ``100% auto`` 裁掉底下空白
    """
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
        "source": "fetch",
    }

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
            # Playwright APIRequest 有时比 iframe fetch 少踩 CORS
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

    # 回退：藏叠层后截元素，再裁到 background-size:100% auto 的内容高
    meta["source"] = "screenshot_crop"
    if bg_locator is None:
        raise SliderCaptchaError("background-image 拉取失败且无 bg_locator 可截图")
    frame.evaluate(
        """() => {
      window.__tc_prev_vis = [];
      document.querySelectorAll('.tc-fg-item').forEach(el => {
        window.__tc_prev_vis.push([el, el.style.visibility]);
        el.style.visibility = 'hidden';
      });
    }"""
    )
    try:
        from .slider_double import _screenshot_bytes

        png, css_w, css_h = _screenshot_bytes(bg_locator)
    finally:
        frame.evaluate(
            """() => {
      (window.__tc_prev_vis || []).forEach(([el, v]) => { el.style.visibility = v; });
      window.__tc_prev_vis = null;
    }"""
        )

    img = _decode_image(png)
    # 无原图比例时：经验上内容约占元素高度的 80%（底下是滑轨占位）
    content_h = int(round(img.shape[0] * 0.82))
    content_h = max(80, min(img.shape[0], content_h))
    cropped = img[:content_h, :]
    meta["nat_w"] = float(cropped.shape[1])
    meta["nat_h"] = float(cropped.shape[0])
    return (
        _png_from_ndarray(cropped),
        int(css_w),
        int(cropped.shape[0]),
        meta,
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
) -> dict[str, Any]:
    """在页面上尝试过腾讯双缺口滑块（干净底图 + 边缘匹配）。"""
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
        def _click_reload() -> None:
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

        if not moved:
            log.warning("步骤:拖动未产生位移，已点刷新")
            _click_reload()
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

        # 已拖动但未过：必须刷新，否则 piece 停在错位，下一轮 dx≈0
        log.warning("步骤:已拖动但验证未过，刷新换题 last_dx=%.1f", dx)
        _click_reload()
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
