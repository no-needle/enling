# -*- coding: utf-8 -*-
"""通用双缺口滑块：本地 OpenCV 匹配位移 + Playwright 拖动（不接打码平台）。

对齐影刀
--------
影刀 ``activity_jfbym.std_slider_double_captcha`` 流程是：
1. 分别截 ``slider_ele`` / ``background_ele``
2. 云码 ``type=11268/20111`` 返回 ``[x, y]``
3. 拖动滑块

本模块第 2 步改为本地算法。单背景整图（腾讯 ``#slideBg``）优先：
**滑块轮廓 ↔ 缺口轮廓** 的 Canny 边缘 ``matchTemplate``，
拖动距离按**中心对齐**：``dx = (gap_x + gap_w/2) - (piece_x + piece_w/2)``。

知识点
------
- 缺口与拼图纹理不同，但外形一致 → 比灰度块匹配更稳
- 滑块小图常带透明通道：双图路径只用 alpha>阈值区域做模板
- Playwright ``locator.screenshot`` 是设备像素；拖动用 CSS 像素，
  需按 ``css_width / img_width`` 缩放
- 拖动轨迹：``build_human_drag_path``（先快后慢 + 略超再回）→ ``human_drag`` 落鼠表；
  降低匀速/过快被风控的概率（非对抗加密，仅行为近似）

标准库 / 第三方
--------------
"""

from __future__ import annotations

# random：拖动轨迹微扰动，避免完全直线。
import random

# time：步间短暂停顿。
import time

# typing：入参与返回。
from typing import Any, Sequence

# numpy：图像数组运算。
import numpy as np

# cv2（OpenCV）：解码、Canny、matchTemplate。常用 API：
# cv2.imdecode / Canny / matchTemplate / minMaxLoc
import cv2

__all__ = [
    "SliderCaptchaError",
    "build_human_drag_path",
    "find_gap_box",
    "find_gap_x",
    "find_slider_offset",
    "human_drag",
    "solve_double_slider",
    "solve_gap_slider",
]


class SliderCaptchaError(Exception):
    """双缺口滑块识别或拖动失败。"""


def _decode_image(data: bytes | np.ndarray) -> np.ndarray:
    """bytes → BGRA/BGR；已是 ndarray 则原样返回。"""
    if isinstance(data, np.ndarray):
        if data.size == 0:
            raise SliderCaptchaError("图像数组为空")
        return data
    raw = bytes(data or b"")
    if not raw:
        raise SliderCaptchaError("图像字节为空")
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise SliderCaptchaError("无法解码图像（需要 PNG/JPEG 等）")
    return img


def _to_gray_edges(img: np.ndarray, *, canny1: int = 100, canny2: int = 200) -> np.ndarray:
    """转灰度并 Canny 边缘；保留 alpha 掩膜（透明处置 0）。"""
    if img.ndim == 2:
        gray = img
        mask = None
    elif img.shape[2] == 4:
        bgr = img[:, :, :3]
        alpha = img[:, :, 3]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        mask = alpha
    else:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        mask = None

    edges = cv2.Canny(gray, canny1, canny2)
    if mask is not None:
        edges = cv2.bitwise_and(edges, edges, mask=(mask > 8).astype(np.uint8) * 255)
    return edges


def _crop_opaque(img: np.ndarray, *, alpha_thresh: int = 8) -> np.ndarray:
    """按 alpha 裁到不透明外接矩形；无 alpha 则原图。"""
    if img.ndim < 3 or img.shape[2] < 4:
        return img
    alpha = img[:, :, 3]
    ys, xs = np.where(alpha > alpha_thresh)
    if len(xs) == 0 or len(ys) == 0:
        return img
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    return img[y0:y1, x0:x1]


def find_slider_offset(
    slide_image: bytes | np.ndarray,
    background_image: bytes | np.ndarray,
    *,
    canny1: int = 100,
    canny2: int = 200,
    left_ignore_ratio: float = 0.18,
) -> tuple[int, int, float]:
    """本地匹配双缺口位移。

    :return: ``(dx, dy, score)`` —— 缺口在背景图上的坐标（图像像素）；
             拖动距离通常就是该 ``dx``（拼图块从左侧出发时）。
    说明：背景左侧常残留拼图块本体，全局最大匹配会落在左侧（dx 很小）。
    因此在 ``left_ignore_ratio`` 以右的区域内取最佳匹配，对准真正缺口。
    """
    slide = _crop_opaque(_decode_image(slide_image))
    background = _decode_image(background_image)

    slide_e = _to_gray_edges(slide, canny1=canny1, canny2=canny2)
    bg_e = _to_gray_edges(background, canny1=canny1, canny2=canny2)

    if slide_e.shape[0] >= bg_e.shape[0] or slide_e.shape[1] >= bg_e.shape[1]:
        raise SliderCaptchaError(
            f"滑块图不小于背景图，无法匹配 slide={slide_e.shape} bg={bg_e.shape}"
        )
    if int(cv2.countNonZero(slide_e)) < 20:
        # 边缘过少时回退用灰度图匹配
        if slide.ndim == 2:
            slide_e = slide
        elif slide.shape[2] == 4:
            slide_e = cv2.cvtColor(slide[:, :, :3], cv2.COLOR_BGR2GRAY)
        else:
            slide_e = cv2.cvtColor(slide, cv2.COLOR_BGR2GRAY)
        if background.ndim == 2:
            bg_e = background
        elif background.shape[2] == 4:
            bg_e = cv2.cvtColor(background[:, :, :3], cv2.COLOR_BGR2GRAY)
        else:
            bg_e = cv2.cvtColor(background, cv2.COLOR_BGR2GRAY)

    result = cv2.matchTemplate(bg_e, slide_e, cv2.TM_CCOEFF_NORMED)
    # result 宽 = bg_w - slide_w + 1；屏蔽左侧「拼图当前位置」
    h, w = result.shape[:2]
    left = max(1, int(w * left_ignore_ratio))
    masked = result.copy()
    masked[:, :left] = -1.0
    _min_v, max_v, _min_loc, max_loc = cv2.minMaxLoc(masked)
    dx, dy = int(max_loc[0]), int(max_loc[1])
    score = float(max_v)
    # 若屏蔽后仍过弱，回退全局最大，再与缺口投影比较
    if score < 0.25:
        _min_v2, max_v2, _min_loc2, max_loc2 = cv2.minMaxLoc(result)
        gap_x = find_gap_x(background, left_ignore_ratio=left_ignore_ratio)
        # 取更靠右且合理的候选
        candidates = [
            (int(max_loc2[0]), int(max_loc2[1]), float(max_v2)),
            (gap_x, 0, 0.3),
        ]
        dx, dy, score = max(candidates, key=lambda t: (t[0], t[2]))
    if score < 0.12 and dx < left:
        raise SliderCaptchaError(f"匹配置信度过低 score={score:.3f} dx={dx}")
    return dx, dy, score


def _ease_out_cubic(t: float) -> float:
    """先快后慢（靠近终点减速）。``t∈[0,1]`` → ``[0,1]``。"""
    t = max(0.0, min(1.0, float(t)))
    return 1.0 - (1.0 - t) ** 3


def _ease_in_out_quad(t: float) -> float:
    """回拉段用：中间稍快、两端更柔。``t∈[0,1]`` → ``[0,1]``。"""
    t = max(0.0, min(1.0, float(t)))
    if t < 0.5:
        return 2.0 * t * t
    return 1.0 - (-2.0 * t + 2.0) ** 2 / 2.0


def build_human_drag_path(
    dx: float,
    dy: float = 0.0,
    *,
    steps: int = 40,
    overshoot_px: float | None = None,
    overshoot_ratio: float = 0.06,
    jitter_y: float = 1.15,
) -> list[tuple[float, float]]:
    """生成相对起点的人手滑块轨迹（CSS 像素偏移序列）。

    行为约定（各业务滑块共用，勿再平行实现）
    ----------------------------------------
    1. **先快后慢**：主行程用 cubic ease-out，起步快、贴近目标时减速。
    2. **略超再回**：水平方向先越过目标一小段，再柔和拉回 ``dx``
       （模拟人手校正；过冲默认约 ``|dx|*6%``，夹在 4～14px）。
    3. **微抖动**：中间点加少量纵向噪声，首末点贴目标、无抖动。

    返回 ``[(ox, oy), ...]``，最后一点精确为 ``(dx, dy)``。
    纯函数，便于单测；真正落鼠表由 ``human_drag`` 调用。
    """
    target_x = float(dx)
    target_y = float(dy)
    n = max(16, int(steps))
    # 过冲：显式像素优先；否则按路程比例，并限制上下界避免大位移甩飞
    if overshoot_px is not None:
        osh = float(overshoot_px)
    else:
        mag = abs(target_x)
        osh = mag * float(overshoot_ratio)
        osh = max(4.0, min(14.0, osh)) if mag >= 8 else min(3.0, mag * 0.2)
    if target_x < 0:
        osh = -osh
    elif target_x == 0:
        osh = 0.0

    # 约 78% 步走到「目标+过冲」，其余步拉回；太短路程则不过冲
    if abs(osh) < 0.5 or abs(target_x) < 8:
        osh = 0.0
        n_go = n
        n_back = 0
    else:
        n_back = max(4, int(round(n * 0.22)))
        n_go = max(8, n - n_back)

    tip_x = target_x + osh
    tip_y = target_y
    points: list[tuple[float, float]] = []

    for i in range(1, n_go + 1):
        t = _ease_out_cubic(i / n_go)
        ox = tip_x * t
        oy = tip_y * t
        # 中间点微抖；首点与「无回拉时的末点」贴目标轴线
        if 1 < i < n_go or (n_back > 0 and i == n_go):
            oy += random.uniform(-jitter_y, jitter_y)
        points.append((ox, oy))

    for i in range(1, n_back + 1):
        t = _ease_in_out_quad(i / n_back)
        # tip → target
        ox = tip_x + (target_x - tip_x) * t
        oy = tip_y + (target_y - tip_y) * t
        if i != n_back:
            oy += random.uniform(-jitter_y * 0.6, jitter_y * 0.6)
        points.append((ox, oy))

    if not points:
        points.append((target_x, target_y))
    else:
        points[-1] = (target_x, target_y)
    return points


def drag_dx_by_centers(
    gap_x: float,
    piece_x: float,
    *,
    gap_w: float = 0.0,
    piece_w: float = 0.0,
) -> float:
    """按「滑块中心 → 缺口中心」算水平拖动距离。

    知识点：腾讯码拼图与缺口外接框宽度可能差几像素；用左缘相减会系统性偏一点，
    中心对齐更稳。若缺宽度则退化为左缘差 ``gap_x - piece_x``。
    """
    gw = float(gap_w) if float(gap_w) > 1 else 0.0
    pw = float(piece_w) if float(piece_w) > 1 else 0.0
    if gw > 0 and pw > 0:
        return (float(gap_x) + gw / 2.0) - (float(piece_x) + pw / 2.0)
    if gw > 0:
        return (float(gap_x) + gw / 2.0) - float(piece_x)
    if pw > 0:
        return float(gap_x) - (float(piece_x) + pw / 2.0)
    return float(gap_x) - float(piece_x)


def human_drag(
    page: Any,
    slider: Any,
    dx: float,
    dy: float = 0.0,
    *,
    steps: int = 40,
    hold_ms: int = 120,
    overshoot_px: float | None = None,
    overshoot_ratio: float = 0.06,
) -> None:
    """在 Playwright page 上把 ``slider`` 元素拖动 ``(dx, dy)`` CSS 像素。

    轨迹走公共 ``build_human_drag_path``：**先快后慢、略超再回**，步间延时前短后长，
    避免匀速/过快被风控。腾讯码 / 抖店 human_gate 等一律复用本入口。

    ``slider`` 可为 Locator / ElementHandle；优先 ``page.mouse`` 逐步 ``move``。

    知识点：CDP 连接的多标签场景下，必须先 ``bring_to_front`` +
    ``locator.hover()`` 再 ``mouse.down``，否则按下落在错误页面，
    滑块 ``left`` 完全不动（蜂鸟腾讯码实测）。
    """
    try:
        page.bring_to_front()
    except Exception:
        pass

    box = slider.bounding_box()
    if not box:
        raise SliderCaptchaError("滑块元素无 bounding_box，无法拖动")

    start_x = box["x"] + box["width"] / 2
    start_y = box["y"] + box["height"] / 2

    # 先 hover 再显式 move 到中心（CDP 下只 hover 偶发未真正落入 iframe）
    mouse = page.mouse
    try:
        slider.hover(timeout=3_000)
    except Exception:
        pass
    box2 = slider.bounding_box()
    if box2:
        start_x = box2["x"] + box2["width"] / 2
        start_y = box2["y"] + box2["height"] / 2

    path = build_human_drag_path(
        float(dx),
        float(dy),
        steps=max(16, int(steps)),
        overshoot_px=overshoot_px,
        overshoot_ratio=overshoot_ratio,
    )

    mouse.move(start_x, start_y)
    time.sleep(0.10)
    mouse.down()
    time.sleep(max(0.0, hold_ms) / 1000.0)

    total = len(path)
    for i, (ox, oy) in enumerate(path, start=1):
        # steps=1：每步一次事件，避免合成插值被 iframe 吃掉
        mouse.move(start_x + ox, start_y + oy, steps=1)
        # 前半稍快、后半（含回拉）更慢，整体勿过快
        progress = i / float(total)
        base = 0.016 + 0.032 * (progress ** 1.4)
        time.sleep(base + random.uniform(0.0, 0.012))

    mouse.up()
    time.sleep(0.08)


def _screenshot_bytes(locator: Any) -> tuple[bytes, float, float]:
    """截**指定元素**图，返回 (png_bytes, css_width, css_height)。

    约定：只用 ``locator.screenshot`` / ``page.screenshot(clip=元素框)``，
    **禁止**无 clip 的整页截图。腾讯 ``#slideBg`` 等有动画时
    ``locator.screenshot`` 可能卡在 stable；失败再按 bounding_box clip 裁切。
    """
    box = locator.bounding_box()
    if not box or box["width"] <= 1 or box["height"] <= 1:
        raise SliderCaptchaError("截图目标不可见或尺寸过小")

    def _clip_element_box() -> bytes:
        """仅截元素矩形，不是整屏。"""
        page = locator.page
        clip = {
            "x": float(box["x"]),
            "y": float(box["y"]),
            "width": float(box["width"]),
            "height": float(box["height"]),
        }
        try:
            return page.screenshot(
                type="png",
                clip=clip,
                timeout=8_000,
                animations="disabled",
            )
        except TypeError:
            return page.screenshot(type="png", clip=clip, timeout=8_000)

    try:
        # 优先元素自身截图（含 iframe 内 #slideBg）
        png = locator.screenshot(
            type="png", timeout=5_000, animations="disabled"
        )
    except TypeError:
        try:
            png = locator.screenshot(type="png", timeout=5_000)
        except Exception:
            png = _clip_element_box()
    except Exception:
        try:
            png = _clip_element_box()
        except Exception as exc:
            raise SliderCaptchaError(f"元素截图失败: {exc}") from exc
    return png, float(box["width"]), float(box["height"])


def _img_size(png: bytes) -> tuple[int, int]:
    img = _decode_image(png)
    h, w = img.shape[:2]
    return int(w), int(h)


def solve_double_slider(
    page: Any,
    *,
    background: Any,
    slider: Any,
    drag_target: Any | None = None,
    retry: int = 5,
    offset: Sequence[float] | float = 0,
    settle_sec: float = 1.2,
    still_visible: Any | None = None,
    horizontal_only: bool = True,
) -> dict[str, Any]:
    """在页面上解双缺口滑块。

    :param background: 背景图 Locator（大图 / 缺口所在）
    :param slider: 缺口小图 Locator（用于识别；也可同时作拖动把手）
    :param drag_target: 实际拖动的元素；默认等于 ``slider``
                         （腾讯码常见：识别用拼图块，拖动用底部滑条）
    :param retry: 失败重试次数
    :param offset: 额外像素补偿；标量加在 x，或 ``(ox, oy)``
    :param still_visible: 若提供 Locator，拖完后该元素仍可见则视为失败再试
    :param horizontal_only: 为 True 时只拖 x（底部滑条场景）
    :return: 最后一次 ``{dx, dy, score, attempt}``
    """
    check_vis = background if still_visible is None else still_visible

    ox, oy = 0.0, 0.0
    if isinstance(offset, (int, float)):
        ox = float(offset)
    elif offset is not None and len(offset) >= 1:
        ox = float(offset[0])
        if len(offset) >= 2:
            oy = float(offset[1])

    drag_el = drag_target if drag_target is not None else slider
    last: dict[str, Any] = {}
    attempts = max(1, int(retry))

    for i in range(attempts):
        bg_png, bg_css_w, _bg_css_h = _screenshot_bytes(background)
        slide_png, _s_css_w, _s_css_h = _screenshot_bytes(slider)

        dx_img, dy_img, score = find_slider_offset(slide_png, bg_png)
        img_w, _img_h = _img_size(bg_png)
        scale = (bg_css_w / img_w) if img_w > 0 else 1.0
        # 位移过小多半对上了左侧拼图本体 → 改用缺口投影
        if dx_img < max(40, int(img_w * 0.12)):
            try:
                gap_x = find_gap_x(bg_png)
                if gap_x > dx_img:
                    dx_img, dy_img, score = gap_x, 0, max(score, 0.35)
            except SliderCaptchaError:
                pass
        dx = dx_img * scale + ox
        dy = 0.0 if horizontal_only else (dy_img * scale + oy)

        last = {
            "dx": dx,
            "dy": dy,
            "dx_img": dx_img,
            "dy_img": dy_img,
            "score": score,
            "scale": scale,
            "attempt": i + 1,
        }

        human_drag(page, drag_el, dx, dy)
        time.sleep(max(0.3, settle_sec))

        try:
            if check_vis is not None and check_vis.count() > 0:
                if not check_vis.first.is_visible():
                    return last
            else:
                return last
        except Exception:
            return last

    raise SliderCaptchaError(
        f"双缺口滑块重试 {attempts} 次仍未通过 last={last}"
    )


def _to_gray(bg: np.ndarray) -> np.ndarray:
    if bg.ndim == 2:
        return bg
    if bg.shape[2] == 4:
        return cv2.cvtColor(bg[:, :, :3], cv2.COLOR_BGR2GRAY)
    return cv2.cvtColor(bg, cv2.COLOR_BGR2GRAY)


def _bbox_ok(
    x: int,
    y: int,
    bw: int,
    bh: int,
    *,
    h: int,
    w: int,
    right: int,
) -> bool:
    """拼图块外接框常识过滤：近似方、别通天、别吞掉半幅天空。"""
    area = bw * bh
    if area < max(400, (w * h) // 100):
        return False
    # 单块通常只占画面一小块；过大多半是亮背景被低阈值吞进连通域
    if area > (w * h) // 5:
        return False
    if bw < 24 or bh < 24:
        return False
    if bw > min(right * 0.72, w * 0.36):
        return False
    if bh > h * 0.55:
        return False
    ratio = bw / max(1, bh)
    # 左右带凸耳时略扁/略宽都正常；过扁多半是半截描边
    if ratio < 0.45 or ratio > 2.0:
        return False
    if min(bw, bh) < 28 and abs(1.0 - ratio) > 0.55:
        return False
    # 不要整列通天的边框 / 顶栏
    if bh > h * 0.88:
        return False
    if bw > right * 0.92 and bh > h * 0.7:
        return False
    if y < 2 and bh > h * 0.6:
        return False
    return True


def _outline_ring_score(white: np.ndarray, x: int, y: int, bw: int, bh: int) -> float:
    """白描边应集中在外圈：环上亮、内芯相对不亮 → 高分。"""
    roi = white[y : y + bh, x : x + bw]
    if roi.size == 0 or bh < 8 or bw < 8:
        return 0.0
    t = max(2, min(bw, bh) // 10)
    ring = np.concatenate(
        [
            roi[:t, :].ravel(),
            roi[-t:, :].ravel(),
            roi[:, :t].ravel(),
            roi[:, -t:].ravel(),
        ]
    )
    inner = roi[t : bh - t, t : bw - t]
    if inner.size < 16:
        return float(ring.mean()) / 255.0
    ring_m = float(ring.mean()) / 255.0
    inner_m = float(inner.mean()) / 255.0
    # 真正描边：环亮、芯暗；亮天空整块则环芯都亮 → 分低
    return max(0.0, ring_m - 0.65 * inner_m)


def _iter_puzzle_windows(
    gray: np.ndarray,
    *,
    x_max: int | None = None,
    min_score: float = 16.0,
    top_k: int = 8,
) -> list[tuple[int, int, int, int]]:
    """形态学梯度环滑窗，找拼图块/缺口近方形位置。

    知识点：``MORPH_GRADIENT`` ≈ 局部膨胀-腐蚀，对细描边敏感。
    强 CLOSE 连通域易把沙丘纹理糊成整幅；改用固定边长滑窗评
    「外圈梯度高、内芯相对低」，在沙漠/草地亮底上更稳。
    返回 ``(x, y, w, h)``，已按分数 NMS。
    """
    h, w = gray.shape[:2]
    x_limit = w - 36 if x_max is None else max(36, int(x_max))
    grad = cv2.morphologyEx(
        gray,
        cv2.MORPH_GRADIENT,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
    )
    scores: list[tuple[float, int, int, int]] = []
    y_limit = max(40, int(h * 0.78))
    for y in range(4, y_limit, 3):
        for x in range(4, x_limit, 3):
            for size in (36, 42, 48, 54):
                if x + size >= w or y + size >= h:
                    continue
                if x_max is not None and x + size > int(x_max) + 4:
                    continue
                win = grad[y : y + size, x : x + size]
                ring = np.concatenate(
                    [
                        win[:3, :].ravel(),
                        win[-3:, :].ravel(),
                        win[:, :3].ravel(),
                        win[:, -3:].ravel(),
                    ]
                )
                inner = win[5 : size - 5, 5 : size - 5]
                if inner.size < 16:
                    continue
                sc = float(ring.mean()) - 0.45 * float(inner.mean())
                if sc < min_score:
                    continue
                scores.append((sc, x, y, size))
    scores.sort(key=lambda t: t[0], reverse=True)
    kept: list[tuple[int, int, int, int]] = []
    for sc, x, y, size in scores:
        if any(abs(x - kx) < 18 and abs(y - ky) < 18 for kx, ky, _kw, _kh in kept):
            continue
        kept.append((x, y, size, size))
        if len(kept) >= top_k:
            break
    return kept


def _find_left_piece_bbox(
    gray: np.ndarray, *, search_ratio: float = 0.48
) -> tuple[int, int, int, int] | None:
    """在左区估拼图块外接框。

    腾讯整图常见：左侧拼图带**亮白描边**，右侧缺口是同形暗影。
    优先级：白边环分 → 梯度环滑窗（沙漠/草地亮底兜底）→ Canny 连通域。
    滑块永远是最左侧那块。
    """
    h, w = gray.shape[:2]
    right = max(24, int(w * search_ratio))
    best: tuple[float, int, int, int, int] | None = None

    # 1) 白描边：含较低阈值以收全凸耳，但靠 ring_score 挡住亮背景误框
    for thr in (160, 170, 180, 190, 200, 210, 220):
        white = (gray >= thr).astype(np.uint8) * 255
        roi = white[:, :right].copy()
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
        roi = cv2.morphologyEx(roi, cv2.MORPH_CLOSE, kernel, iterations=2)
        cnts, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in cnts:
            x, y, bw, bh = cv2.boundingRect(c)
            if not _bbox_ok(x, y, bw, bh, h=h, w=w, right=right):
                continue
            ring = _outline_ring_score(white, x, y, bw, bh)
            if ring < 0.08:
                continue
            dens = float(white[y : y + bh, x : x + bw].mean())
            if dens < 10:
                continue
            ratio = bw / max(1, bh)
            squareness = 1.0 - min(1.0, abs(1.0 - ratio))
            # 外圈描边分主导；面积取对数避免大框碾压小真块
            score = (
                ring * 2.4
                + squareness * 0.45
                + 0.35 * np.log1p(bw * bh)
                + 0.15 * (dens / 255.0)
            )
            if best is None or score > best[0]:
                best = (float(score), x, y, bw, bh)

    if best is not None:
        _s, x, y, bw, bh = best
        return x, y, bw, bh

    # 2) 梯度环滑窗：白描边在亮沙/草地上失效时的主路径。
    # 列表已按环分降序；取左区+上半屏最高分（下半易是滑轨/水印噪声）。
    windows = _iter_puzzle_windows(gray, x_max=right, top_k=8)
    y_max = int(h * 0.62)
    for x, y, bw, bh in windows:
        if x <= int(w * 0.30) and y <= y_max:
            return x, y, bw, bh
    for x, y, bw, bh in windows:
        if x <= int(w * 0.30):
            return x, y, bw, bh

    # 3) 回退：左区 Canny 连通域（弱描边）
    edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 50, 140)
    roi = edges[:, :right].copy()
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3))
    roi = cv2.morphologyEx(roi, cv2.MORPH_CLOSE, kernel, iterations=2)
    cnts, _ = cv2.findContours(roi, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    edge_best: tuple[int, int, int, int, int] | None = None
    for c in cnts:
        x, y, bw, bh = cv2.boundingRect(c)
        if not _bbox_ok(x, y, bw, bh, h=h, w=w, right=right):
            continue
        area = bw * bh
        if edge_best is None or area > edge_best[0]:
            edge_best = (area, x, y, bw, bh)
    if edge_best is None:
        return None
    _a, x, y, bw, bh = edge_best
    return x, y, bw, bh


def _piece_edge_template(piece_gray: np.ndarray) -> np.ndarray:
    """从拼图块灰度抠「轮廓边」作模板。

    知识点：缺口与滑块纹理不同，但**外形轮廓**一致；用 Canny 边缘做
    ``matchTemplate``，比灰度块匹配更能跨纹理对准缺口。再轻微膨胀，
    容忍 1~2px 描边宽度差。
    """
    blur = cv2.GaussianBlur(piece_gray, (3, 3), 0)
    edges = cv2.Canny(blur, 50, 150)
    if int(cv2.countNonZero(edges)) < 30:
        edges = cv2.Canny(piece_gray, 30, 100)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    return cv2.dilate(edges, kernel, iterations=1)


def _match_edge_peaks(
    bg_edges: np.ndarray,
    piece_edges: np.ndarray,
    *,
    mask_left: int,
    piece_y: int,
    y_tol: int,
    top_k: int = 6,
) -> list[tuple[float, int, int]]:
    """在背景边缘图上滑窗匹配拼图轮廓，返回 [(score, x, y), ...]（已滤左侧）。"""
    if (
        piece_edges.shape[0] >= bg_edges.shape[0]
        or piece_edges.shape[1] >= bg_edges.shape[1]
    ):
        return []
    if int(cv2.countNonZero(piece_edges)) < 20:
        return []
    result = cv2.matchTemplate(bg_edges, piece_edges, cv2.TM_CCOEFF_NORMED)
    masked = result.copy()
    cut = max(1, min(int(mask_left), masked.shape[1] - 1))
    masked[:, :cut] = -1.0
    flat = masked.ravel()
    k = min(top_k, flat.size)
    if k <= 0:
        return []
    idxs = np.argpartition(flat, -k)[-k:]
    peaks: list[tuple[float, int, int]] = []
    for i in idxs:
        score = float(flat[int(i)])
        if score < 0.18:
            continue
        yy, xx = divmod(int(i), masked.shape[1])
        # 同水平带：滑块与缺口 y 应对齐
        if abs(int(yy) - int(piece_y)) > y_tol:
            continue
        peaks.append((score, int(xx), int(yy)))
    peaks.sort(key=lambda t: t[0], reverse=True)
    # 非极大抑制：相近 x 只留最高分
    kept: list[tuple[float, int, int]] = []
    for sc, xx, yy in peaks:
        if any(abs(xx - kx) < 12 for _s, kx, _ky in kept):
            continue
        kept.append((sc, xx, yy))
    return kept


def _gap_by_edge_match(
    gray: np.ndarray, *, left_ignore_ratio: float = 0.28
) -> dict[str, int | float] | None:
    """滑块轮廓 ↔ 缺口轮廓边缘匹配，定位拖动距离。

    做法
    ----
    1. 左区找拼图块外接框（白描边优先）
    2. 抠块 Canny 轮廓作模板
    3. 在整图 Canny / 「局部更暗」边缘图上 ``matchTemplate``
    4. 屏蔽左侧本体；在同 y 带取最高相关峰 → 缺口左上角
    5. ``dx`` 按中心对齐：``(gap_x+gap_w/2) - (piece_x+piece_w/2)``

    双缺口图会出现两个近同分峰；默认取相关最高者（真缺口通常更贴合轮廓）。
    """
    h, w = gray.shape[:2]
    bbox = _find_left_piece_bbox(gray)
    if bbox is None:
        return None
    x0, y0, bw, bh = bbox
    piece = gray[y0 : y0 + bh, x0 : x0 + bw]
    if piece.size < 100:
        return None
    piece_e = _piece_edge_template(piece)

    # 背景边缘：Canny + 更暗差分 + 形态学梯度（亮沙/草地缺口轮廓更稳）
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    bg_canny = cv2.Canny(blur, 50, 150)
    bg_canny_lo = cv2.Canny(blur, 30, 90)
    big = cv2.GaussianBlur(gray, (31, 31), 0)
    darker = cv2.subtract(big, gray)
    bg_dark_e = cv2.Canny(darker, 25, 80)
    grad = cv2.morphologyEx(
        gray,
        cv2.MORPH_GRADIENT,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
    )
    _, bg_grad = cv2.threshold(grad, 35, 255, cv2.THRESH_BINARY)

    # 屏蔽到块右缘之后，避免匹配回自身
    mask_left = max(
        x0 + max(bw // 2, 16),
        int(w * left_ignore_ratio),
        x0 + 8,
    )
    y_tol = max(10, bh // 2)

    all_peaks: list[tuple[float, int, int, str]] = []
    for name, bg_e in (
        ("canny", bg_canny),
        ("canny_lo", bg_canny_lo),
        ("darker", bg_dark_e),
        ("grad", bg_grad),
    ):
        for sc, xx, yy in _match_edge_peaks(
            bg_e,
            piece_e,
            mask_left=mask_left,
            piece_y=y0,
            y_tol=y_tol,
        ):
            all_peaks.append((sc, xx, yy, name))

    # 梯度环窗口候选：在已知「像拼图」的位置上取相关，抑制纹理假峰
    for cx, cy, cw, ch in _iter_puzzle_windows(gray, x_max=None, top_k=8):
        if cx < mask_left:
            continue
        if abs(cy - y0) > y_tol + 8:
            continue
        # 用块同尺寸在候选处裁边缘，与模板算归一化相关
        tw, th = int(piece_e.shape[1]), int(piece_e.shape[0])
        if cx + tw > w or cy + th > h:
            continue
        for name, bg_e in (("canny", bg_canny), ("grad", bg_grad)):
            patch = bg_e[cy : cy + th, cx : cx + tw]
            if patch.shape != piece_e.shape:
                continue
            # 零均值相关，避免全黑块虚高
            a = piece_e.astype(np.float32).ravel()
            b = patch.astype(np.float32).ravel()
            a = a - a.mean()
            b = b - b.mean()
            denom = float(np.linalg.norm(a) * np.linalg.norm(b))
            if denom < 1e-3:
                continue
            sc = float(np.dot(a, b) / denom)
            if sc >= 0.18:
                all_peaks.append((sc, cx, cy, f"win_{name}"))

    if not all_peaks:
        return None
    all_peaks.sort(key=lambda t: t[0], reverse=True)
    score, gx, gy, src = all_peaks[0]
    # 位移过小 → 仍贴在本体附近，不可信
    if abs(gx - x0) < max(24, int(w * 0.08)):
        return None
    if score < 0.22:
        return None

    dx = int(
        round(
            drag_dx_by_centers(
                float(gx), float(x0), gap_w=float(bw), piece_w=float(bw)
            )
        )
    )
    return {
        "x": int(gx),
        "y": int(gy),
        "w": int(bw),
        "h": int(bh),
        "area": int(bw * bh),
        "score": float(score),
        "method": "edge_match",
        "edge_src": src,
        "piece_x": int(x0),
        "piece_y": int(y0),
        "dx": dx,
    }


def _gap_by_piece_match(
    gray: np.ndarray, *, left_ignore_ratio: float = 0.35
) -> dict[str, int | float] | None:
    """整图里左侧有拼图块、右侧有缺口时：抠左块灰度 → 右侧模板匹配（弱于边缘法）。"""
    h, w = gray.shape[:2]
    bbox = _find_left_piece_bbox(gray)
    if bbox is None:
        return None
    x0, y0, bw, bh = bbox
    # 去掉过薄白边，取块心
    pad = max(2, min(bw, bh) // 12)
    piece = gray[y0 + pad : y0 + bh - pad, x0 + pad : x0 + bw - pad]
    if piece.size < 100 or piece.shape[0] < 12 or piece.shape[1] < 12:
        piece = gray[y0 : y0 + bh, x0 : x0 + bw]
    if piece.shape[0] >= h or piece.shape[1] >= w:
        return None

    result = cv2.matchTemplate(gray, piece, cv2.TM_CCOEFF_NORMED)
    rh, rw = result.shape[:2]
    left = max(1, int(rw * left_ignore_ratio), x0 + bw // 2)
    masked = result.copy()
    masked[:, :left] = -1.0
    _min_v, max_v, _min_loc, max_loc = cv2.minMaxLoc(masked)
    if float(max_v) < 0.25:
        return None
    gx, gy = int(max_loc[0]), int(max_loc[1])
    # 匹配点是块左上；若几乎等于左侧原位则无效
    if abs(gx - x0) < max(20, w * 0.08):
        return None
    pw = int(piece.shape[1])
    ph = int(piece.shape[0])
    return {
        "x": gx,
        "y": gy,
        "w": pw,
        "h": ph,
        "area": int(ph * pw),
        "score": float(max_v),
        "method": "piece_match",
        "piece_x": int(x0),
        "piece_y": int(y0),
        "dx": int(
            round(
                drag_dx_by_centers(
                    float(gx), float(x0), gap_w=float(pw), piece_w=float(pw)
                )
            )
        ),
    }


def _gap_by_binary_cc(
    gray: np.ndarray,
    *,
    left_ignore_ratio: float = 0.18,
    border_ignore: int = 4,
) -> dict[str, int | float] | None:
    """二值化（含局部更暗差分）+ 连通域。平坦背景更有效；树皮纹理作兜底。"""
    h, w = gray.shape[:2]
    left = max(8, int(w * left_ignore_ratio))
    blur = cv2.GaussianBlur(gray, (5, 5), 0)

    binaries: list[np.ndarray] = []
    # 局部更暗：大模糊 - 原图，突出缺口阴影（纹理图比全局阈值稳）
    big = cv2.GaussianBlur(gray, (41, 41), 0)
    diff = cv2.subtract(big, gray)
    for t in (25, 30, 35, 40):
        _, b = cv2.threshold(diff, t, 255, cv2.THRESH_BINARY)
        binaries.append(b)
    _, otsu = cv2.threshold(
        blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU
    )
    binaries.append(otsu)
    for t in (100, 120, 140):
        _, b = cv2.threshold(blur, t, 255, cv2.THRESH_BINARY_INV)
        binaries.append(b)

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    candidates: list[tuple[float, dict[str, int | float]]] = []

    for binary in binaries:
        closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel, iterations=2)
        closed = cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel, iterations=1)
        closed[int(h * 0.92) :, :] = 0
        closed[:, :left] = 0
        num, _labels, stats, _cents = cv2.connectedComponentsWithStats(
            closed, connectivity=8
        )
        for i in range(1, num):
            x0, y0, bw, bh, area = (int(v) for v in stats[i])
            if area < max(150, (w * h) // 250):
                continue
            if area > (w * h) // 3:
                continue
            if x0 < left:
                continue
            if x0 <= border_ignore or x0 + bw >= w - border_ignore:
                continue
            ratio = bw / max(1, bh)
            if ratio < 0.35 or ratio > 2.8:
                continue
            if bw < w * 0.05 or bw > w * 0.45:
                continue
            if bh < h * 0.10 or bh > h * 0.85:
                continue
            squareness = 1.0 - min(1.0, abs(1.0 - ratio))
            score = (x0 / w) * 0.45 + (area / (w * h)) * 0.35 + squareness * 0.20
            candidates.append(
                (
                    score,
                    {
                        "x": x0,
                        "y": y0,
                        "w": bw,
                        "h": bh,
                        "area": area,
                        "score": float(score),
                        "method": "binary_cc",
                    },
                )
            )

    if not candidates:
        return None
    candidates.sort(key=lambda t: t[0], reverse=True)
    return candidates[0][1]


def find_gap_box(
    background_image: bytes | np.ndarray,
    *,
    left_ignore_ratio: float = 0.18,
    border_ignore: int = 4,
) -> dict[str, int | float]:
    """定位缺口外接框（单背景图，不接打码）。

    优先级
    ------
    1. **滑块↔缺口边缘像素匹配**（白描边抠块 + Canny 轮廓 ``matchTemplate``）
    2. **左块灰度模板匹配右侧缺口**
    3. **二值 / 局部更暗差分 + 连通域**
    4. 边缘投影回退

    返回值除 ``x/y/w/h`` 外，边缘匹配成功时还带 ``piece_x`` / ``dx``
    （``dx`` 为滑块中心到缺口中心的水平距离，供拖动直接使用）。
    """
    bg = _decode_image(background_image)
    gray = _to_gray(bg)
    h, w = gray.shape[:2]
    if w < 20 or h < 20:
        raise SliderCaptchaError("背景过小，无法估缺口")

    edge_hit = _gap_by_edge_match(
        gray, left_ignore_ratio=max(0.25, left_ignore_ratio)
    )
    if edge_hit is not None:
        return edge_hit

    matched = _gap_by_piece_match(
        gray, left_ignore_ratio=max(0.3, left_ignore_ratio + 0.12)
    )
    if matched is not None:
        return matched

    cc = _gap_by_binary_cc(
        gray,
        left_ignore_ratio=left_ignore_ratio,
        border_ignore=border_ignore,
    )
    if cc is not None:
        return cc

    # 回退：边缘投影
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 80, 160)
    col_sum = edges.astype(np.float32).sum(axis=0)
    left = max(8, int(w * left_ignore_ratio))
    right = max(left + 5, w - max(5, w // 25))
    region = col_sum[left:right]
    if region.size == 0:
        raise SliderCaptchaError("二值连通域与投影均未找到缺口")
    smooth = np.convolve(region, np.ones(5, dtype=np.float32) / 5.0, mode="same")
    x = int(np.argmax(smooth)) + left
    return {
        "x": x,
        "y": 0,
        "w": 0,
        "h": 0,
        "area": 0,
        "score": 0.1,
        "method": "edge_proj",
        "dx": x,
    }


def find_gap_x(
    background_image: bytes | np.ndarray,
    *,
    canny1: int = 80,
    canny2: int = 160,
    left_ignore_ratio: float = 0.18,
) -> int:
    """定位缺口横坐标（优先边缘匹配 / 连通域，失败再投影）。

    ``canny1/canny2`` 仅用于连通域失败时的投影回退。
    """
    _ = (canny1, canny2)  # 回退路径内部写死常用阈值；保留参数兼容旧调用
    box = find_gap_box(
        background_image, left_ignore_ratio=left_ignore_ratio
    )
    return int(box["x"])


# 兼容旧名
find_gap_x_on_background = find_gap_x


def solve_gap_slider(
    page: Any,
    *,
    background: Any,
    drag_target: Any,
    retry: int = 5,
    offset: float = 0.0,
    settle_sec: float = 1.2,
    still_visible: Any | None = None,
    left_ignore_ratio: float = 0.12,
    start_offset: float | None = None,
) -> dict[str, Any]:
    """单背景图找缺口，再模拟拖动滑块（横向）。

    适用：只有 ``#slideBg`` 一类整图、拖动条在下方的场景。

    拖动距离
    --------
    按**滑块中心 → 缺口中心**：
    ``dx = (gap_x + gap_w/2) - (start_offset + piece_w/2)``。
    ``start_offset`` 优先用入参（DOM ``piece.offsetLeft``）。
    """
    check_vis = background if still_visible is None else still_visible
    last: dict[str, Any] = {}
    attempts = max(1, int(retry))

    for i in range(attempts):
        bg_png, bg_css_w, _bg_css_h = _screenshot_bytes(background)
        box = find_gap_box(bg_png, left_ignore_ratio=left_ignore_ratio)
        gap_x = int(box["x"])
        gap_w = float(box.get("w") or 0)
        piece_w = float(box.get("w") or 0)  # 同形块，宽近似
        # 起始左缘：入参 DOM > 图像 piece_x > 0
        inset = (
            float(start_offset)
            if start_offset is not None and float(start_offset) > 0
            else float(box["piece_x"])
            if box.get("piece_x") is not None
            else 0.0
        )
        if inset > 0 or gap_w > 0:
            dx_img = drag_dx_by_centers(
                float(gap_x), inset, gap_w=gap_w, piece_w=piece_w or gap_w
            )
        elif "dx" in box:
            dx_img = float(box["dx"])
        else:
            dx_img = float(gap_x)
        img_w, _img_h = _img_size(bg_png)
        scale = (bg_css_w / img_w) if img_w > 0 else 1.0
        dx = dx_img * scale + float(offset)

        last = {
            "dx": dx,
            "dy": 0.0,
            "gap_x_img": gap_x,
            "dx_img": dx_img,
            "start_offset": inset,
            "scale": scale,
            "attempt": i + 1,
            "mode": str(box.get("method", "gap")),
            "score": float(box.get("score", 0.0)),
            "piece_x": box.get("piece_x"),
        }
        human_drag(page, drag_target, dx, 0.0)
        time.sleep(max(0.3, settle_sec))

        # 成功判定：背景/弹层消失，或 iframe 关闭
        try:
            if check_vis is not None and check_vis.count() > 0:
                if not check_vis.first.is_visible():
                    return last
            else:
                return last
        except Exception:
            return last
        # 未消失也先返回位移供上层观察；由 retry 循环继续
        # （部分站点成功后背景短暂仍在）

    raise SliderCaptchaError(
        f"缺口滑块重试 {attempts} 次仍未通过 last={last}"
    )
