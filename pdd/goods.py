# -*- coding: utf-8 -*-
"""上架后的校验：商品在线状态 + 商品素材/审核状态。

为什么校验要单独一层
--------------------
``submit`` 返回 ``success: true`` 只代表「提交单已受理」，不代表商品真的在线上
能买到。影刀流程最后一步就是打开 ``https://mobile.yangkeduo.com/goods.html?goods_id=...``
看一眼商品页；本模块把这个动作接口化，供 pipeline 收尾调用。

两个校验维度互补
----------------
| 维度 | 数据源 | 能回答什么 |
|------|--------|------------|
| 在线状态 | 手机端商品页 HTML | 商品是否对外可见（可能在审核中，此时页面不可访问） |
| 素材/审核 | ``giraffe/mms/material/goodsMaterialInfo`` | 素材审到哪一步（``check_status`` / 驳回原因） |

注意：审核期的商品页可能「打不开」是正常的（平台先审后上），所以
``verify_published(..., allow_pending=True)`` 会把「页面打不开但 submit 成功」
判为 ``pending`` 而不是失败。

标准库 / 第三方依赖
------------------
- ``dataclasses``：把校验结果收成一个对象，方便写进报告与飞书回写。
- ``re``：从 HTML 里抠 ``<title>`` 与商品名。
- ``typing``：标注。
- ``requests``：直接抓公开商品页（不带登录态——和真实买家的视角一致）。
"""

from __future__ import annotations

# dataclass：校验结果对象。
from dataclasses import dataclass, field

# re：从 HTML 里取标题 / 判断错误页特征。
import re

# typing：标注。
from typing import Any

# requests：抓手机端商品页（游客视角）。
import requests

from .client import PddApiError, PddClient
from .material import GoodsMaterial, get_goods_material

# 手机端商品详情页（影刀 process68 用的同一条地址）。
GOODS_PAGE_URL = "https://mobile.yangkeduo.com/goods.html?goods_id={goods_id}"

# 页面里出现这些字样，基本可以判定「不在售 / 已下架 / 不存在」。
_OFFLINE_HINTS = (
    "商品已下架",
    "商品不存在",
    "宝贝不存在",
    "该商品已失效",
    "页面找不到",
    "goods not found",
)

# 审核期常见的提示语，用来区分「不存在的错误」和「还在审」。
_PENDING_HINTS = (
    "审核",
    "稍后再来",
    "正在上架",
)

_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

# 前端渲染壳页的固定标题：实测任何 goods_id（含不存在的）都是这些。
_SHELL_TITLES = {"拼多多", "多多", "pinduoduo", "商品详情"}

__all__ = [
    "GOODS_PAGE_URL",
    "GoodsPageState",
    "GoodsVerifyResult",
    "fetch_goods_page",
    "verify_published",
    "get_material_status",
]


@dataclass
class GoodsPageState:
    """公开商品页的一次抓取结果（纯 HTTP，不代表登录态）。"""

    goods_id: int
    status_code: int = 0
    final_url: str = ""
    title: str = ""
    online: bool = False
    pending: bool = False
    reason: str = ""
    html_size: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "goods_id": self.goods_id,
            "status_code": self.status_code,
            "final_url": self.final_url,
            "title": self.title,
            "online": self.online,
            "pending": self.pending,
            "reason": self.reason,
            "html_size": self.html_size,
        }


@dataclass
class GoodsVerifyResult:
    """发布后的综合校验结果。"""

    goods_id: int
    state: str = "unknown"  # online / pending / offline / unknown
    ok: bool = False
    page: GoodsPageState | None = None
    material: GoodsMaterial | None = None
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "goods_id": self.goods_id,
            "state": self.state,
            "ok": self.ok,
            "reasons": list(self.reasons),
            "page": self.page.to_dict() if self.page else None,
            "material": _material_dict(self.material),
        }


def _material_dict(material: GoodsMaterial | None) -> dict[str, Any] | None:
    """``GoodsMaterial`` → 报告用 dict。

    ``GoodsMaterial`` 是 ``frozen`` 值对象且不带 ``to_dict``（保持与抓包字段一一对应、
    不掺展示逻辑），报告层在这里按需拍平，避免把 ``raw`` 整包塞进报告。
    """
    if material is None:
        return None
    return {
        "latest_material_id": material.latest_material_id,
        "latest_material": material.latest_material,
        "check_status": material.check_status,
        "check_comment": material.check_comment,
        "online_material": material.online_material,
        "has_material": material.has_material,
        "is_online": material.is_online,
    }


def _extract_title(html: str) -> str:
    """从 HTML 里取标题：先 ``<title>``，再 ``og:title``，最后放弃。"""
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if match:
        return re.sub(r"\s+", " ", match.group(1)).strip()[:200]
    match = re.search(r'property="og:title"\s+content="([^"]{1,200})"', html, re.I)
    return match.group(1).strip() if match else ""


def _decode_html(resp: requests.Response) -> str:
    """把响应体解成文本。

    为什么不用 ``resp.text``：服务端没声明 charset 时 requests 按 ISO-8859-1 兜底，
    中文全变乱码，「已下架 / 审核中」这类关键字就匹配不到了。拼多多页面是 UTF-8，
    所以优先按 UTF-8 解码，失败再退回 requests 的猜测。
    """
    raw = resp.content or b""
    if raw:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    return resp.text or ""


def fetch_goods_page(
    goods_id: int,
    *,
    timeout: float = 20,
    session: requests.Session | None = None,
) -> GoodsPageState:
    """抓一次公开商品页，判定 在线 / 审核中 / 不在线 / 无法判定。

    实测结论（2026-12-01）：``mobile.yangkeduo.com/goods.html`` 是**纯前端渲染壳**，
    任何 goods_id（含 1、2 这种不存在的）都返回同一个 64KB 的 HTML、标题都是
    「拼多多」。所以 HTML 只能证明「页面能打开」，不能证明「商品在线」——
    这里宁可返回 ``unknown``，也不把壳页当成在线证据。

    判定顺序（先证据后推断）：
    1. HTTP 非 2xx → 不在线（404 最常见）；
    2. 页面命中「已下架 / 不存在」字样 → 不在线；
    3. 页面命中「审核 / 稍后再来」字样 → 审核中；
    4. 页面里有真实商品标题（非「拼多多」这类站点名）→ 在线；
    5. 其余 → 未知，交给 ``verify_published`` 用素材/后台状态兜底。
    """
    state = GoodsPageState(goods_id=int(goods_id))
    url = GOODS_PAGE_URL.format(goods_id=int(goods_id))
    http = session or requests.Session()
    try:
        resp = http.get(
            url,
            headers={"user-agent": _UA, "accept": "text/html,application/xhtml+xml"},
            timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001 — 网络问题归入 unknown，不误判为下架
        state.reason = f"抓取失败: {type(exc).__name__}: {exc}"
        return state

    state.status_code = resp.status_code
    state.final_url = resp.url or url
    html = _decode_html(resp)
    state.html_size = len(html)
    state.title = _extract_title(html)
    lowered = html.lower()

    if resp.status_code >= 400:
        state.reason = f"HTTP {resp.status_code}"
        return state

    for hint in _OFFLINE_HINTS:
        if hint.lower() in lowered:
            state.reason = f"页面提示「{hint}」"
            return state

    for hint in _PENDING_HINTS:
        if hint.lower() in lowered:
            state.pending = True
            state.reason = f"页面提示「{hint}」，可能在审核中"
            return state

    # 只有拿到「像商品名的标题」才算在线证据；站点名/空标题都是壳页
    title = state.title.strip()
    if title and title not in _SHELL_TITLES and len(title) > 2:
        state.online = True
        state.reason = f"商品页标题：{title}"
        return state

    state.reason = (
        "页面是前端渲染壳（HTML 里没有商品信息，任何 goods_id 都长这样），"
        "不能据此判定在线；以素材/后台状态为准"
    )
    return state


def get_material_status(
    client: PddClient,
    goods_id: int,
    *,
    material_type: int = 1,
) -> GoodsMaterial | None:
    """取商品素材/审核状态；接口报错时返回 ``None``（校验是附加信息，不阻断主流程）。"""
    try:
        # 注意参数名是 type_（接口字段叫 type，Python 侧加下划线避讳内置名）
        return get_goods_material(client, goods_id, type_=material_type)
    except PddApiError:
        return None
    except Exception:  # noqa: BLE001
        return None


def verify_published(
    goods_id: int,
    *,
    client: PddClient | None = None,
    expect_title: str | None = None,
    allow_pending: bool = True,
    timeout: float = 20,
) -> GoodsVerifyResult:
    """发布后的综合校验。

    判定优先级：**后台素材状态 > 页面壳**。原因是手机端商品页是纯前端渲染，
    抓到的 HTML 里没有商品信息（实测任何 goods_id 都一样），不能作为在线证据。

    :param allow_pending: 审核期「已提交但没有线上证据」判 ``pending`` 且 ``ok=True``；
        设为 False 时只有真正在线才算通过。
    """
    result = GoodsVerifyResult(goods_id=int(goods_id))
    page = fetch_goods_page(goods_id, timeout=timeout)
    result.page = page

    # 先拿后台素材状态（有 Session 时）；它是「提交是否落地」的硬证据
    material: GoodsMaterial | None = None
    if client is not None:
        material = get_material_status(client, goods_id)
        result.material = material

    if page.online:
        result.state = "online"
        if expect_title:
            plain = re.sub(r"[\s\-_/|]+", "", expect_title)
            if plain and plain not in re.sub(r"[\s\-_/|]+", "", page.title):
                result.reasons.append(
                    f"页面标题与期望不一致：{page.title!r} 不含 {expect_title!r}"
                )
        result.ok = not result.reasons
        return result

    if page.pending:
        result.state = "pending"
        result.ok = bool(allow_pending)
        result.reasons.append(page.reason)
        return result

    if page.status_code >= 400 or "页面提示" in page.reason:
        # 明确的错误页 / 下架提示：判不在线（不看素材）
        result.state = "offline"
        result.ok = False
        result.reasons.append(page.reason)
        return result

    # 页面无法判定（壳页）：用素材状态兜底
    if material is not None:
        if material.is_online:
            result.state = "online"
            result.ok = True
            result.reasons.append("后台已显示线上素材")
            return result
        if material.has_material:
            result.state = "submitted"
            result.ok = bool(allow_pending)
            result.reasons.append(
                "后台已有素材（latest_material 非空），页面为前端壳无法判定线上状态"
            )
            return result

    result.state = "unknown"
    result.ok = False
    result.reasons.append(page.reason)
    if material is not None:
        result.reasons.append("后台素材位为空：可能还没提交成功或审核未写入")
    return result
