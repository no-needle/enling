# -*- coding: utf-8 -*-
"""抖店上架运营侧防风控（间隔 / 命中阻塞 / 模拟人手旁路请求）。

职责
----
1. 识别发品通道类风控（如 code=10013「非官方途径」）
2. 单间随机等待，降低连发节奏
3. 命中后阻塞，等人在控制台输入 ``continue`` 再继续
4. 提交前打若干人手打开创建页常见、低风险接口（失败不阻断）

说明：本模块**不**绕过平台对「非官方发品」的判定，也不改走开放平台 API。

知识点
------
- 风控文案与业务码可能同时出现在 ``report["block"]`` / ``add_resp``
- 旁路请求对齐 ``PUBLISH_FLOW.md``：``canCreateGood`` / ``list``；
  避免 ``previewDetail`` 乱扫
- 阻塞门与 ``human_gate`` 滑块等待类似，但是口令解阻而非等页面 UI

标准库 / 第三方
--------------
"""

from __future__ import annotations

# os：读 DOUDIAN_ANTI_RISK* / 间隔秒数。
import os

# random：单间间隔与旁路请求之间的抖动。
import random

# sys：stderr 提示人工；stdin 读解阻口令。
import sys

# time：sleep。
import time

# dataclasses：AntiRiskConfig。
from dataclasses import dataclass

# typing：报告 / ProductPublisher。
from typing import Any

from taskhub_core.runlog import get_logger

# 发品通道 / 模拟发品类风控文案（小写匹配）
_RISK_TEXT_HINTS = (
    "非官方",
    "非正规",
    "发品方式可能存在异常",
    "疑似通过非官方",
    "模拟发品",
    "严禁使用非正规",
    "通过抖店开放平台正规流程",
    "平台严禁使用非正规技术手段",
)

# 明确业务码（字符串比较）
_RISK_CODES = {"10013"}

# 控制台解阻口令（小写）
_UNBLOCK_WORDS = frozenset({"continue", "ok", "go", "继续", "解阻"})


# 商家后台商品列表（下一单上传前随机逛）
GOODS_LIST_URL = "https://fxg.jinritemai.com/ffa/g/list"
# 刚上架商品在商家后台的编辑/详情入口（带 product_id）
GOODS_DETAIL_URL_TMPL = (
    "https://fxg.jinritemai.com/ffa/g/create?product_id={product_id}"
)


@dataclass(frozen=True)
class AntiRiskConfig:
    """防风控开关与间隔（可由 env / payload 覆盖）。

    默认档位按「单次正式上架墙钟约 3 分钟」估：业务操作约 1.5–2 分钟，
    传图后等待约 40–60 秒；循环发品时单间再留 45–75 秒冷却。
    """

    enabled: bool = True
    # 单间：本单结束后 → 下一单开始上传前（默认约 45–75 秒）
    interval_min_sec: float = 45.0
    interval_max_sec: float = 75.0
    # 传图全部成功后 → 调 getSchema/addWithSchema 前（默认 40–60 秒）
    post_upload_min_sec: float = 40.0
    post_upload_max_sec: float = 60.0
    simulate_prefetch: bool = True
    block_on_risk: bool = True
    # 下一单上传前随机打开列表或刚上架详情
    browse_before_next: bool = True
    # 干跑跳过长间隔，避免调试干等
    skip_interval_when_dry: bool = True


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


def load_anti_risk_config(
    raw: dict[str, Any] | None = None,
) -> AntiRiskConfig:
    """从 payload.anti_risk 与环境变量合并配置（payload 优先）。"""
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

    amin = _pick_float(
        "interval_min_sec", "DOUDIAN_PUBLISH_INTERVAL_MIN_SEC", 45.0
    )
    amax = _pick_float(
        "interval_max_sec", "DOUDIAN_PUBLISH_INTERVAL_MAX_SEC", 75.0
    )
    if amax < amin:
        amin, amax = amax, amin
    pumin = _pick_float(
        "post_upload_min_sec", "DOUDIAN_POST_UPLOAD_WAIT_MIN_SEC", 40.0
    )
    pumax = _pick_float(
        "post_upload_max_sec", "DOUDIAN_POST_UPLOAD_WAIT_MAX_SEC", 60.0
    )
    if pumax < pumin:
        pumin, pumax = pumax, pumin
    return AntiRiskConfig(
        enabled=_pick_bool("enabled", "DOUDIAN_ANTI_RISK", True),
        interval_min_sec=max(0.0, amin),
        interval_max_sec=max(0.0, amax),
        post_upload_min_sec=max(0.0, pumin),
        post_upload_max_sec=max(0.0, pumax),
        simulate_prefetch=_pick_bool(
            "simulate_prefetch", "DOUDIAN_ANTI_RISK_SIMULATE", True
        ),
        block_on_risk=_pick_bool("block_on_risk", "DOUDIAN_ANTI_RISK_BLOCK", True),
        browse_before_next=_pick_bool(
            "browse_before_next", "DOUDIAN_ANTI_RISK_BROWSE_BEFORE_NEXT", True
        ),
        skip_interval_when_dry=_pick_bool(
            "skip_interval_when_dry",
            "DOUDIAN_ANTI_RISK_SKIP_INTERVAL_DRY",
            True,
        ),
    )


def looks_like_publish_risk_text(*parts: Any) -> bool:
    """任意片段是否像「非官方发品 / 通道风控」文案。"""
    blob = " ".join(str(p or "") for p in parts)
    if not blob.strip():
        return False
    low = blob.lower()
    for h in _RISK_TEXT_HINTS:
        if h.lower() in low:
            return True
    return False


def extract_risk_code(payload: Any) -> str:
    """从 dict / 嵌套结构里抽出业务 code（字符串）。"""
    if isinstance(payload, dict):
        for key in ("code", "st", "err_code", "errNo"):
            if key in payload and payload[key] is not None:
                return str(payload[key]).strip()
        data = payload.get("data")
        if isinstance(data, dict):
            return extract_risk_code(data)
    return ""


def detect_publish_risk(
    report: dict[str, Any] | None = None,
    *,
    exc: BaseException | None = None,
    text: str | None = None,
) -> tuple[bool, str]:
    """判断上架报告/异常是否命中发品通道风控。

    :return: ``(是否命中, 原因摘要)``
    """
    chunks: list[str] = []
    if text:
        chunks.append(str(text))
    if exc is not None:
        chunks.append(str(exc))
    if isinstance(report, dict):
        for b in report.get("block") or []:
            chunks.append(str(b))
        for w in report.get("warn") or []:
            chunks.append(str(w))
        add_resp = report.get("add_resp")
        if isinstance(add_resp, dict):
            chunks.append(str(add_resp.get("code") or ""))
            chunks.append(str(add_resp.get("msg") or ""))
            code = extract_risk_code(add_resp)
            if code in _RISK_CODES and looks_like_publish_risk_text(
                add_resp.get("msg"), *chunks
            ):
                return True, f"code={code} msg={add_resp.get('msg') or ''}"[:300]
            if code in _RISK_CODES:
                # 10013 在本仓也用于 SKU 图类目限制；需文案佐证才当通道风控
                if looks_like_publish_risk_text(add_resp.get("msg"), *chunks):
                    return True, f"code={code}"[:300]
        # block 文案直接命中
        joined = " | ".join(chunks)
        if looks_like_publish_risk_text(joined):
            return True, joined[:300]
        code = extract_risk_code(add_resp) if isinstance(add_resp, dict) else ""
        if code in _RISK_CODES and looks_like_publish_risk_text(joined):
            return True, f"code={code}"
    else:
        joined = " | ".join(chunks)
        if looks_like_publish_risk_text(joined):
            return True, joined[:300]
    return False, ""


def _sleep_range(
    lo: float,
    hi: float,
    *,
    label: str,
    log: Any | None = None,
) -> float:
    """在 [lo, hi] 内随机 sleep；两端都 ≤0 则跳过。"""
    logger = log or get_logger("doudian.publish.anti_risk")
    lo_f = float(lo)
    hi_f = float(hi)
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


def sleep_publish_interval(
    cfg: AntiRiskConfig,
    *,
    do_submit: bool = True,
    log: Any | None = None,
) -> float:
    """单间随机休眠（下一单上传前）；返回实际秒数（跳过时为 0）。"""
    logger = log or get_logger("doudian.publish.anti_risk")
    if not cfg.enabled:
        return 0.0
    if cfg.skip_interval_when_dry and not do_submit:
        logger.info("步骤:防风控单间隔过（dry-run）")
        return 0.0
    return _sleep_range(
        cfg.interval_min_sec,
        cfg.interval_max_sec,
        label="单间间隔",
        log=logger,
    )


def sleep_after_uploads(
    cfg: AntiRiskConfig,
    *,
    do_submit: bool = True,
    log: Any | None = None,
) -> float:
    """全部传图成功后、提交 ``addWithSchema`` 前随机等待。

    说明：``getSchema`` 已在首张主图上传后提前触发，此处只挡最终提交节奏。
    """
    logger = log or get_logger("doudian.publish.anti_risk")
    if not cfg.enabled:
        return 0.0
    if cfg.skip_interval_when_dry and not do_submit:
        logger.info("步骤:防风控传图后等待跳过（dry-run）")
        return 0.0
    return _sleep_range(
        cfg.post_upload_min_sec,
        cfg.post_upload_max_sec,
        label="传图后等提交",
        log=logger,
    )


def resolve_browse_url(
    *,
    product_id: str | None = None,
) -> tuple[str, str]:
    """下一单前随机选逛店 URL。

    :return: ``(kind, url)``；kind 为 ``list`` / ``detail``。
    无 product_id 时只能去列表页。
    """
    pid = str(product_id or "").strip()
    if pid and random.random() < 0.5:
        return "detail", GOODS_DETAIL_URL_TMPL.format(product_id=pid)
    return "list", GOODS_LIST_URL


def browse_before_next_product(
    page: Any,
    *,
    cfg: AntiRiskConfig,
    product_id: str | None = None,
    log: Any | None = None,
) -> str:
    """下一单上传前随机打开商品列表或刚上架详情；返回实际打开的 URL。

    失败只打日志，不抛错（避免打断循环）。
    """
    logger = log or get_logger("doudian.publish.anti_risk")
    if not cfg.enabled or not cfg.browse_before_next:
        return ""
    if page is None:
        logger.warning("步骤:下一单前逛店跳过（无 page）")
        return ""
    kind, url = resolve_browse_url(product_id=product_id)
    logger.info("步骤:下一单前随机逛店 kind=%s url=%s", kind, url)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        # 短停：像人手扫一眼列表/详情
        time.sleep(random.uniform(2.0, 6.0))
    except Exception as exc:  # noqa: BLE001
        logger.warning("步骤:下一单前逛店失败（继续）: %s", exc)
        return url
    return url


def _notify_risk(reason: str) -> None:
    try:
        from taskhub_feishu import notify_text

        notify_text(
            "[抖店上架] 命中发品风控，已阻塞自动提交。"
            f"请在控制台输入 continue 解阻。\n原因: {reason[:400]}",
            channel="alert",
            strict=False,
        )
    except Exception:  # noqa: BLE001
        pass


def wait_for_human_risk_unblock(
    *,
    reason: str = "",
    poll_s: float | None = None,
) -> None:
    """阻塞直到 stdin 读到解阻口令（continue / ok / 继续 …）。"""
    log = get_logger("doudian.publish.anti_risk")
    why = (reason or "命中发品通道风控").strip()
    poll = (
        float(poll_s)
        if poll_s is not None
        else _env_float("DOUDIAN_ANTI_RISK_POLL_SECONDS", 5.0)
    )
    poll = max(1.0, poll)
    _notify_risk(why)
    print(
        f"\n[防风控] 已阻塞自动上架。\n原因: {why}\n"
        f"确认可继续后，在此控制台输入 continue 并回车。\n",
        file=sys.stderr,
        flush=True,
    )
    log.warning("步骤:防风控阻塞 reason=%s", why[:200])
    # 非交互环境：stdin 不可用则只能死等轮询提示（避免静默狂发）
    while True:
        try:
            line = sys.stdin.readline()
        except Exception:  # noqa: BLE001
            line = ""
        if line:
            word = line.strip().lower()
            if word in _UNBLOCK_WORDS:
                log.info("步骤:防风控已解阻 word=%s", word)
                print("[防风控] 已解阻，继续循环。", file=sys.stderr, flush=True)
                return
            print(
                f"[防风控] 未识别「{line.strip()}」，请输入 continue",
                file=sys.stderr,
                flush=True,
            )
            continue
        # 空读：可能无 TTY；周期性提示，避免误以为卡死
        print(
            "[防风控] 仍在阻塞，输入 continue 解阻…",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(poll)


def simulate_manual_prefetch(
    pub: Any,
    *,
    cfg: AntiRiskConfig | None = None,
    report: dict[str, Any] | None = None,
) -> list[str]:
    """提交前模拟人手常见旁路请求；返回已尝试步骤名。

    ``pub``：``ProductPublisher``（需 ``can_create_good`` / ``list_products``）。
    """
    log = get_logger("doudian.publish.anti_risk")
    conf = cfg or load_anti_risk_config()
    out_report = report if isinstance(report, dict) else None
    tried: list[str] = []
    if not conf.enabled or not conf.simulate_prefetch:
        return tried

    def _pause() -> None:
        time.sleep(random.uniform(0.4, 1.8))

    # 1) canCreateGood
    try:
        pub.can_create_good()
        tried.append("canCreateGood")
        log.info("步骤:防风控旁路 canCreateGood OK")
    except Exception as exc:  # noqa: BLE001
        msg = f"canCreateGood 旁路失败: {exc}"
        log.warning("步骤:%s", msg)
        if out_report is not None:
            out_report.setdefault("warn", []).append(msg)
    _pause()

    # 2) 商品列表小翻页
    try:
        pub.list_products(page=1, page_size=5)
        tried.append("list")
        log.info("步骤:防风控旁路 list OK")
    except Exception as exc:  # noqa: BLE001
        msg = f"list 旁路失败: {exc}"
        log.warning("步骤:%s", msg)
        if out_report is not None:
            out_report.setdefault("warn", []).append(msg)
    _pause()

    # 3) getAvailableComponent（软调用；路径以抓包为准，失败忽略）
    client = getattr(pub, "client", None)
    if client is not None and hasattr(client, "get"):
        try:
            client.get(
                "/product/tproduct/getAvailableComponent",
                params={"page": 1, "pageSize": 10},
            )
            tried.append("getAvailableComponent")
            log.info("步骤:防风控旁路 getAvailableComponent OK")
        except Exception as exc:  # noqa: BLE001
            msg = f"getAvailableComponent 旁路失败（可忽略）: {exc}"
            log.info("步骤:%s", msg)
            if out_report is not None:
                out_report.setdefault("warn", []).append(msg)

    if out_report is not None and tried:
        out_report.setdefault("ok", []).append(
            "防风控旁路: " + ",".join(tried)
        )
    return tried


def apply_risk_flags(report: dict[str, Any]) -> bool:
    """若命中风控则写入 ``report['risk_blocked']=True``，返回是否命中。"""
    hit, reason = detect_publish_risk(report)
    if hit:
        report["risk_blocked"] = True
        report["risk_reason"] = reason
        report.setdefault("block", [])
        if reason and reason not in report["block"]:
            # 已有 block 时不重复堆；仅补标记
            pass
    return hit
