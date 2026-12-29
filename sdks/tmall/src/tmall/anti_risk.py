# -*- coding: utf-8 -*-
"""天猫上架 / 登录防风控：滑块阻塞 + 传图/提交节奏随机等待。

设计取舍
--------
- 对齐抖店 ``wait_for_human_risk_unblock`` / ``wait_for_human_captcha``：
  **不硬刚**平台人机，命中后阻塞，避免接口狂重试把账号打得更紧。
- 有 Playwright ``page`` 时：可打开 ``punish_url``，并轮询页面直至滑块消失；
  同时仍接受控制台口令 ``continue``（无 TTY / 调度器场景）。
- 纯 Session 上架无浏览器时：只靠口令解阻；解阻后由调用方决定是否重试提交。
- **节奏**（对齐抖店 pipeline/anti_risk，配置用 ``TMALL_*``，不改 common）：
  1. 首张上传前稍作停顿（默认 5–10s）
  2. 传图张间随机等待（默认 3–6s）；每上传 5 张再休整 15–30s
  3. 全部传图后、提交前随机等待（默认 40–60s）
  4. 正式上架成功后、回报完成前随机等待（默认 40–60s）
  5. 上传接口一旦要求用户验证，由工作流记录店铺级冷却（默认 30 分钟），
     冷却期内不再进入新的上传、提交

相关知识点
----------
- 天猫发布接口百侠处罚：``ret`` 含 ``VALIDATE`` / ``SM::``，``error=x5sec_punish``
- 登录页阿里 ``#nocaptcha`` / 腾讯 iframe；检测复用 ``tmall.browser.slider_captcha``
- 解阻口令与抖店一致：``continue`` / ``ok`` / ``继续`` 等

标准库
------
"""

from __future__ import annotations

# dataclasses：节奏配置不可变快照。
from dataclasses import dataclass

# os：TMALL_CAPTCHA_WAIT / 间隔环境变量。
import os

# random：张间 / 传图后 / 上架后抖动。
import random

# sys：stderr 提示；stdin 读解阻口令。
import sys

# time：阻塞轮询与 sleep。
import time

# typing：结果字典 / page。
from typing import Any

from taskhub_core.runlog import get_logger

__all__ = [
    "PaceConfig",
    "load_pace_config",
    "looks_like_slider_challenge",
    "punish_url_of",
    "sleep_after_publish",
    "sleep_after_uploads",
    "sleep_before_uploads",
    "sleep_between_uploads",
    "wait_for_human_slider_unblock",
]
# 控制台解阻口令（小写）
_UNBLOCK_WORDS = frozenset({"continue", "ok", "go", "继续", "解阻", "c"})

# 接口/文案侧滑块与处罚提示
_SLIDER_TEXT_HINTS = (
    "x5sec",
    "滑块",
    "拖动",
    "人机",
    "验证码",
    "punish",
    "baxia",
    "____json4fe____",
    "taobao-error",
    "sm:",
    "validate",
    "请完成验证",
    "异常流量",
)


def _env_bool(name: str, default: bool) -> bool:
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


@dataclass(frozen=True)
class PaceConfig:
    """传图 / 提交 / 上架后的随机等待（秒）。``enabled=False`` 时全部跳过。

    默认档位包含：上传前 5–10s、张间 3–6s、每 5 张休整 15–30s、传图后
    40–60s、上架后 40–60s；41 张素材的单次正式上架约 6–8 分钟。
    """

    enabled: bool = True
    # 张间：每张上传成功后、下一张前（最后一张不等）
    upload_interval_min_sec: float = 3.0
    upload_interval_max_sec: float = 6.0
    # 全部传图后 → 组表/提交前
    post_upload_min_sec: float = 40.0
    post_upload_max_sec: float = 60.0
    # 正式上架成功后 → 任务回报前
    post_publish_min_sec: float = 40.0
    post_publish_max_sec: float = 60.0
    # 首张上传前先停一下，避免 schema/探活请求后立即进入连续上传
    before_upload_min_sec: float = 5.0
    before_upload_max_sec: float = 10.0
    # 每上传这么多张做一次较长休整；0 关闭
    upload_batch_size: int = 5
    upload_batch_rest_min_sec: float = 15.0
    upload_batch_rest_max_sec: float = 30.0
    # 上传命中用户验证后，该店铺进入冷却的时间（秒）
    risk_cooldown_sec: float = 1800.0
    # 草稿 / dry 跳过长等待，避免联调干等
    skip_long_wait_when_draft: bool = True


def load_pace_config(raw: dict[str, Any] | None = None) -> PaceConfig:
    """``payload.anti_risk`` / ``payload.pace`` 与 ``TMALL_*`` 环境变量合并。"""
    data = dict(raw or {}) if isinstance(raw, dict) else {}

    def _pick_bool(key: str, env: str, default: bool) -> bool:
        if key in data:
            v = data[key]
            if isinstance(v, bool):
                return v
            return str(v).strip().lower() not in ("0", "false", "no", "off", "")
        return _env_bool(env, default)

    def _pick_float(key: str, env: str, default: float) -> float:
        if key in data and data[key] is not None:
            try:
                return float(data[key])
            except (TypeError, ValueError):
                pass
        return _env_float(env, default)

    ulo = _pick_float(
        "upload_interval_min_sec", "TMALL_UPLOAD_INTERVAL_MIN_SEC", 3.0
    )
    uhi = _pick_float(
        "upload_interval_max_sec", "TMALL_UPLOAD_INTERVAL_MAX_SEC", 6.0
    )
    if uhi < ulo:
        ulo, uhi = uhi, ulo
    plo = _pick_float(
        "post_upload_min_sec", "TMALL_POST_UPLOAD_WAIT_MIN_SEC", 40.0
    )
    phi = _pick_float(
        "post_upload_max_sec", "TMALL_POST_UPLOAD_WAIT_MAX_SEC", 60.0
    )
    if phi < plo:
        plo, phi = phi, plo
    alo = _pick_float(
        "post_publish_min_sec", "TMALL_POST_PUBLISH_WAIT_MIN_SEC", 40.0
    )
    ahi = _pick_float(
        "post_publish_max_sec", "TMALL_POST_PUBLISH_WAIT_MAX_SEC", 60.0
    )
    if ahi < alo:
        alo, ahi = ahi, alo
    bulo = _pick_float(
        "before_upload_min_sec", "TMALL_BEFORE_UPLOAD_WAIT_MIN_SEC", 5.0
    )
    buhi = _pick_float(
        "before_upload_max_sec", "TMALL_BEFORE_UPLOAD_WAIT_MAX_SEC", 10.0
    )
    if buhi < bulo:
        bulo, buhi = buhi, bulo
    try:
        batch_size = int(
            _pick_float("upload_batch_size", "TMALL_UPLOAD_BATCH_SIZE", 5)
        )
    except (TypeError, ValueError, OverflowError):
        batch_size = 5
    batch_size = max(0, batch_size)
    brlo = _pick_float(
        "upload_batch_rest_min_sec", "TMALL_UPLOAD_BATCH_REST_MIN_SEC", 15.0
    )
    brhi = _pick_float(
        "upload_batch_rest_max_sec", "TMALL_UPLOAD_BATCH_REST_MAX_SEC", 30.0
    )
    if brhi < brlo:
        brlo, brhi = brhi, brlo
    cooldown = _pick_float(
        "risk_cooldown_sec", "TMALL_UPLOAD_RISK_COOLDOWN_SEC", 1800.0
    )
    return PaceConfig(
        enabled=_pick_bool("enabled", "TMALL_ANTI_RISK_PACE", True),
        upload_interval_min_sec=max(0.0, ulo),
        upload_interval_max_sec=max(0.0, uhi),
        post_upload_min_sec=max(0.0, plo),
        post_upload_max_sec=max(0.0, phi),
        post_publish_min_sec=max(0.0, alo),
        post_publish_max_sec=max(0.0, ahi),
        before_upload_min_sec=max(0.0, bulo),
        before_upload_max_sec=max(0.0, buhi),
        upload_batch_size=batch_size,
        upload_batch_rest_min_sec=max(0.0, brlo),
        upload_batch_rest_max_sec=max(0.0, brhi),
        risk_cooldown_sec=max(0.0, cooldown),
        skip_long_wait_when_draft=_pick_bool(
            "skip_long_wait_when_draft",
            "TMALL_ANTI_RISK_SKIP_LONG_WAIT_DRAFT",
            True,
        ),
    )


def _sleep_range(
    lo: float,
    hi: float,
    *,
    label: str,
    log: Any | None = None,
) -> float:
    """在 [lo, hi] 内随机 sleep；两端都 ≤0 则跳过。"""
    logger = log or get_logger("tmall.anti_risk")
    lo_f = max(0.0, float(lo))
    hi_f = max(0.0, float(hi))
    if hi_f <= 0 and lo_f <= 0:
        return 0.0
    if hi_f < lo_f:
        lo_f, hi_f = hi_f, lo_f
    sec = random.uniform(lo_f, hi_f) if hi_f > lo_f else lo_f
    logger.info(
        "步骤:防风控%s sleep=%.1fs (范围 %.0f–%.0f)", label, sec, lo_f, hi_f
    )
    time.sleep(sec)
    return sec


def sleep_between_uploads(
    cfg: PaceConfig,
    *,
    index: int,
    total: int,
    log: Any | None = None,
) -> float:
    """每张上传成功后、下一张之前随机等待（最后一张不再等）。

    每累计上传 ``upload_batch_size`` 张改用更长的批量休整，打断连续上传
    节奏；默认第 5、10、15……张后都会先休整再继续，而不是等触发风控才停。
    """
    logger = log or get_logger("tmall.anti_risk")
    if not cfg.enabled:
        return 0.0
    if total <= 1 or index >= total - 1:
        return 0.0
    uploaded = index + 1
    batch_size = int(cfg.upload_batch_size or 0)
    if batch_size > 0 and uploaded % batch_size == 0:
        return _sleep_range(
            cfg.upload_batch_rest_min_sec,
            cfg.upload_batch_rest_max_sec,
            label=f"批量休整({uploaded}/{total})",
            log=logger,
        )
    return _sleep_range(
        cfg.upload_interval_min_sec,
        cfg.upload_interval_max_sec,
        label=f"传图张间({index + 1}/{total})",
        log=logger,
    )


def sleep_before_uploads(
    cfg: PaceConfig,
    *,
    log: Any | None = None,
) -> float:
    """首张上传前稍作停顿，避免探活/取 schema 后立即开始连续上传。"""
    if not cfg.enabled:
        return 0.0
    return _sleep_range(
        cfg.before_upload_min_sec,
        cfg.before_upload_max_sec,
        label="上传前预热",
        log=log,
    )


def sleep_after_uploads(
    cfg: PaceConfig,
    *,
    is_formal: bool = True,
    log: Any | None = None,
) -> float:
    """全部传图成功后、提交前随机等待。"""
    logger = log or get_logger("tmall.anti_risk")
    if not cfg.enabled:
        return 0.0
    if cfg.skip_long_wait_when_draft and not is_formal:
        logger.info("步骤:防风控传图后等待跳过（草稿）")
        return 0.0
    return _sleep_range(
        cfg.post_upload_min_sec,
        cfg.post_upload_max_sec,
        label="传图后等提交",
        log=logger,
    )


def sleep_after_publish(
    cfg: PaceConfig,
    *,
    ok: bool,
    is_formal: bool = True,
    log: Any | None = None,
) -> float:
    """正式上架成功后、回报任务完成前随机等待（对齐抖店 once 回报节奏）。"""
    logger = log or get_logger("tmall.anti_risk")
    if not cfg.enabled or not ok:
        return 0.0
    if cfg.skip_long_wait_when_draft and not is_formal:
        logger.info("步骤:防风控上架后等待跳过（草稿）")
        return 0.0
    return _sleep_range(
        cfg.post_publish_min_sec,
        cfg.post_publish_max_sec,
        label="上架后回报前",
        log=logger,
    )


def looks_like_slider_challenge(result: Any) -> bool:
    """判断上架/预检解析结果或任意 dict/文本是否像滑块 / x5sec 处罚。"""
    if result is None:
        return False
    if isinstance(result, str):
        low = result.lower()
        return any(h in low for h in _SLIDER_TEXT_HINTS)
    if not isinstance(result, dict):
        return False
    if result.get("error") == "x5sec_punish":
        return True
    if result.get("looks_like_baxia") is True:
        return True
    if result.get("punish_url"):
        return True
    # 嵌套 submit / preview（publish_formal 汇总）
    for key in ("submit", "preview", "draft"):
        nested = result.get(key)
        if isinstance(nested, dict) and looks_like_slider_challenge(nested):
            return True
    chunks: list[str] = []
    for key in ("error", "error_preview", "preview", "formError", "status"):
        val = result.get(key)
        if val is not None:
            chunks.append(str(val))
    ret = result.get("ret")
    if isinstance(ret, list):
        chunks.extend(str(x) for x in ret)
    blob = " ".join(chunks).lower()
    return any(h in blob for h in _SLIDER_TEXT_HINTS)


def punish_url_of(result: Any) -> str:
    """从解析结果或嵌套 submit/preview 取出处罚页 URL。"""
    if not isinstance(result, dict):
        return ""
    url = result.get("punish_url")
    if url:
        return str(url).strip()
    for key in ("submit", "preview", "draft"):
        nested = result.get(key)
        if isinstance(nested, dict) and nested.get("punish_url"):
            return str(nested.get("punish_url") or "").strip()
    return ""


def _notify(reason: str, *, punish_url: str = "") -> None:
    try:
        from taskhub_feishu import notify_text

        lines = [
            "[天猫上架] 出现滑块/人机验证，已阻塞自动流程。",
            f"原因: {reason}",
        ]
        if punish_url:
            lines.append(f"处罚页: {punish_url}")
        lines.append("请在浏览器完成验证后，于 Worker 控制台输入 continue。")
        notify_text("\n".join(lines), channel="alert", strict=False)
    except Exception:  # noqa: BLE001
        pass


def _page_still_has_captcha(page: Any) -> bool:
    """有 page 时查登录/处罚滑块是否仍可见。"""
    try:
        from tmall.browser.slider_captcha import captcha_actionable, captcha_hint_visible

        return bool(captcha_actionable(page) or captcha_hint_visible(page))
    except Exception:  # noqa: BLE001
        return False


def wait_for_human_slider_unblock(
    *,
    reason: str = "",
    punish_url: str = "",
    page: Any = None,
    poll_s: float | None = None,
) -> None:
    """阻塞直到人工完成滑块，或控制台输入解阻口令。

    - ``TMALL_CAPTCHA_WAIT=0``：不阻塞，直接返回（调用方应视为失败）。
    - 有 ``page`` 且滑块消失 → 解阻。
    - stdin 读到 ``continue`` 等 → 解阻。
    """
    log = get_logger("tmall.anti_risk")
    why = (reason or "检测到滑块/人机验证").strip()
    if not _env_bool("TMALL_CAPTCHA_WAIT", True):
        log.warning("步骤:滑块阻塞已关闭(TMALL_CAPTCHA_WAIT=0) reason=%s", why[:200])
        return

    poll = (
        float(poll_s)
        if poll_s is not None
        else _env_float("TMALL_CAPTCHA_POLL_SECONDS", 5.0)
    )
    poll = max(1.0, poll)
    url = str(punish_url or "").strip()

    _notify(why, punish_url=url)
    print(
        f"\n[天猫防风控] 已阻塞自动上架/登录。\n原因: {why}\n"
        + (f"处罚页: {url}\n" if url else "")
        + "请在浏览器完成滑块后，在此控制台输入 continue 并回车。\n",
        file=sys.stderr,
        flush=True,
    )
    log.warning(
        "步骤:滑块防风控阻塞 reason=%s punish=%s",
        why[:200],
        (url[:80] + "…") if len(url) > 80 else url or "-",
    )

    if page is not None and url:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            log.info("步骤:已打开处罚/验证页")
        except Exception as exc:  # noqa: BLE001
            log.warning("步骤:打开处罚页失败 err=%s", type(exc).__name__)

    # 必须先见过滑块再因「消失」解阻，避免处罚页未渲染时误放行。
    saw_captcha = bool(page is not None and _page_still_has_captcha(page))
    while True:
        if page is not None:
            showing = _page_still_has_captcha(page)
            if showing:
                saw_captcha = True
            elif saw_captcha:
                log.info("步骤:页面人机已消失，解阻")
                print(
                    "[天猫防风控] 页面验证已通过，继续。",
                    file=sys.stderr,
                    flush=True,
                )
                return
        try:
            line = sys.stdin.readline()
        except Exception:  # noqa: BLE001
            line = ""
        if line:
            word = line.strip().lower()
            if word in _UNBLOCK_WORDS:
                log.info("步骤:滑块防风控已解阻 word=%s", word)
                print("[天猫防风控] 已解阻，继续。", file=sys.stderr, flush=True)
                return
            # 控制台可能收到误粘贴的验证码或令牌，错误提示不回显原始输入。
            print(
                "[天猫防风控] 输入无效，请输入 continue",
                file=sys.stderr,
                flush=True,
            )
            continue
        print(
            "[天猫防风控] 仍在阻塞，完成滑块后输入 continue…",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(poll)
