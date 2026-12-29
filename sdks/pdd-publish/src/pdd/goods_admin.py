# -*- coding: utf-8 -*-
"""拼多多商品管理：列表 / 草稿单 / 详情 / 上下架 / 改价。

本文件职责
----------
把「商品列表页」上那几件事做成纯 HTTP 能力，供批量运维脚本调用：

| 动作 | 接口 | 要不要 anti-content |
|------|------|---------------------|
| 在售商品列表 | ``POST /vodka/v2/mms/query/display/mall/goodsList`` | **要** |
| 草稿/提交单列表 | ``POST /glide/v2/mms/query/commit/list`` | 不要 |
| 能否编辑 | ``POST /glide/v2/mms/query/goods/can_edit`` | 不要 |
| 上架前置校验 | ``GET /pg-gusta/v2/mms/query/goods/onsale/check`` | 要 |
| 单个上架 / 下架 | ``POST /vodka/v2/mms/pc/onSale`` / ``offSale`` | 要 |
| 批量上架 / 下架 | ``POST /vodka/v2/mms/batchOnSale`` / ``batchOffSale`` | 要 |
| 列表内改价 | ``POST /glide/v2/mms/price/adjust/adjust_in_list`` | 要 |

这些路径来自对 ``mms.pinduoduo.com`` 页面 JS bundle 的静态扫描（39 个 chunk、13MB）
加真实请求验证，不是猜的。扫描脚本留在 ``pdd/.tmp/probe_js2.py``。

为什么要区分「要不要 anti-content」
-----------------------------------
``glide/*`` 系列（创建/保存/提交/查提交单）是上架主链路，实测纯 HTTP 直接过；
``vodka/*`` 系列（列表/上下架）会对裸请求回 ``54001 操作太过频繁``，
必须带 ``anti-content``。所以本模块的查询/上下架接口都会先 ``client.ensure_anti()``，
而 ``list_commits`` / ``can_edit`` 不用。

请求体字段是怎么确定的
----------------------
不是试出来的，是从前端调用点读出来的（``goods-list.*.chunk.js``）：

```js
// 单个上下架
e.submitOnSale = e => post('/vodka/v2/mms/pc/onSale', {goodsId: e})
e.submitOffSale = e => post('/vodka/v2/mms/pc/offSale', {goodsId: e})
// 批量
post('on' === dir ? '/vodka/v2/mms/batchOnSale' : '/vodka/v2/mms/batchOffSale',
     {goodsIds: ids.map(Number)})
// 上架前风控确认（前端点「上架」时会先过这一下）
post('/vodka/v2/mms/antiRisk/verify', {riskRouter: '1'})
```

相关知识点
----------
- ``goodsId`` / ``goodsIds`` 是驼峰（vodka 系列），``goods_id`` / ``goods_ids`` 是
  下划线（glide / pg-gusta 系列）。同一个后台两套风格，混用就是 400 参数错误。
- 批量接口会 ``parseInt``：前端明确转成数字，字符串 ID 会被拒。
- 上架不是幂等的：目标状态已一致时也建议先 ``check_on_sale`` 再动手，避免无谓写操作。

标准库 / 第三方依赖
------------------
- 全部标准库：``dataclasses`` / ``time`` / ``typing``。
- 网络走 ``pdd.client.PddClient``。
"""

from __future__ import annotations

# dataclass：把商品/提交单做成结构化对象，避免调用方拿裸 dict 猜字段。
from dataclasses import dataclass, field

# time：把接口的秒级时间戳转成人能看的时间。
import time

# typing：类型标注。
from typing import Any, Iterable

from .anti_content import AntiContentMissing
from .client import PddApiError, PddClient, PddRateLimited

__all__ = [
    "GoodsItem",
    "GoodsPage",
    "CommitItem",
    "GoodsAdminError",
    "adjust_price",
    "batch_offsale",
    "batch_onsale",
    "can_edit",
    "check_on_sale",
    "check_off_sale",
    "list_commits",
    "list_goods",
    "offsale",
    "onsale",
]

# 在售列表（vodka，需 anti-content）
GOODS_LIST_PATH = "/vodka/v2/mms/query/display/mall/goodsList"
# 提交单列表（glide，不需要 anti-content）
COMMIT_LIST_PATH = "/glide/v2/mms/query/commit/list"
CAN_EDIT_PATH = "/glide/v2/mms/query/goods/can_edit"
ON_SALE_CHECK_PATH = "/pg-gusta/v2/mms/query/goods/onsale/check"
OFF_SALE_CHECK_PATH = "/pg-gusta/v2/mms/query/goods/offSale/check"
ON_SALE_PATH = "/vodka/v2/mms/pc/onSale"
OFF_SALE_PATH = "/vodka/v2/mms/pc/offSale"
BATCH_ON_SALE_PATH = "/vodka/v2/mms/batchOnSale"
BATCH_OFF_SALE_PATH = "/vodka/v2/mms/batchOffSale"
ANTI_RISK_VERIFY_PATH = "/vodka/v2/mms/antiRisk/verify"
ADJUST_PRICE_PATH = "/glide/v2/mms/price/adjust/adjust_in_list"

# 提交单状态：0=待审/草稿箱可见，2=审核驳回，3=已提交审核中。
# 3 的来源：submit 成功的商品随后立刻出现在 commit/list 里且返回 3
# （2026-12-02 实测：1037177572723 / 1037177690401）。
# 1=审核通过在在售商品上更常见，但那一状态通常不再留在 commit/list，样本待补。
CHECK_STATUS_TEXT = {
    0: "待审核",
    1: "审核通过",
    2: "审核驳回",
    3: "审核中",
}


class GoodsAdminError(Exception):
    """商品管理操作失败（参数/状态不满足等）。"""


def _fmt_ts(value: Any) -> str:
    """接口给的是秒级时间戳；0 或空返回空串（不要显示 1970）。"""
    try:
        seconds = int(value or 0)
    except (TypeError, ValueError):
        return ""
    if seconds <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seconds))


@dataclass
class GoodsItem:
    """在售/下架商品的一条记录（vodka goodsList 的 ``goods_list[]``）。"""

    goods_id: int
    goods_name: str = ""
    goods_sn: str = ""
    cat_id: int = 0
    cat_name: str = ""
    quantity: int = 0
    is_onsale: bool = False
    thumb_url: str = ""
    # ``sku_price`` 是「拼单价」数组（分），``sku_group_price`` 是「单买价」数组。
    sku_price: list[int] = field(default_factory=list)
    sku_group_price: list[int] = field(default_factory=list)

    @property
    def price_min_yuan(self) -> float | None:
        """最低拼单价（元）；没有 SKU 价格时返回 None。"""
        values = [p for p in self.sku_price if isinstance(p, int) and p > 0]
        return round(min(values) / 100, 2) if values else None

    @property
    def group_price_min_yuan(self) -> float | None:
        """最低单买价（元）。"""
        values = [p for p in self.sku_group_price if isinstance(p, int) and p > 0]
        return round(min(values) / 100, 2) if values else None

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> "GoodsItem":
        return cls(
            goods_id=int(raw.get("id") or raw.get("goods_id") or 0),
            goods_name=str(raw.get("goods_name") or ""),
            goods_sn=str(raw.get("goods_sn") or ""),
            cat_id=int(raw.get("cat_id") or 0),
            cat_name=str(raw.get("cat_name") or ""),
            quantity=int(raw.get("quantity") or 0),
            is_onsale=bool(raw.get("is_onsale", True)),
            thumb_url=str(raw.get("hd_thumb_url") or raw.get("thumb_url") or ""),
            sku_price=[int(x) for x in (raw.get("sku_price") or []) if isinstance(x, int)],
            sku_group_price=[
                int(x) for x in (raw.get("sku_group_price") or []) if isinstance(x, int)
            ],
        )


@dataclass
class GoodsPage:
    """一页商品。``total`` 是满足条件的总数（用于翻页）。"""

    total: int = 0
    items: list[GoodsItem] = field(default_factory=list)
    session_id: str = ""

    def __len__(self) -> int:
        return len(self.items)


@dataclass
class CommitItem:
    """一条「提交单」—— 草稿箱/审核中的商品（glide commitList 的 ``list[]``）。"""

    goods_id: int
    goods_commit_id: int
    goods_name: str = ""
    goods_sn: str = ""
    cat_id: int = 0
    check_status: int = 0
    updated_at: str = ""
    thumb_url: str = ""
    reject_comment: str = ""

    @property
    def status_text(self) -> str:
        return CHECK_STATUS_TEXT.get(self.check_status, f"未知({self.check_status})")

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> "CommitItem":
        return cls(
            goods_id=int(raw.get("goods_id") or 0),
            goods_commit_id=int(raw.get("id") or raw.get("goods_commit_id") or 0),
            goods_name=str(raw.get("goods_name") or ""),
            goods_sn=str(raw.get("goods_sn") or ""),
            cat_id=int(raw.get("cat_id") or 0),
            check_status=int(raw.get("check_status") or 0),
            updated_at=_fmt_ts(raw.get("updated_at")),
            thumb_url=str(raw.get("hd_thumb_url") or raw.get("carousel_first_url") or ""),
            reject_comment=str(raw.get("reject_comment") or ""),
        )


def _require_anti(client: PddClient) -> None:
    """调用 vodka 接口前确保手上有一份 anti-content。

    ``ensure_anti()`` 统一调用 pdd-anti-content 本地生成器或 HTTP 服务；依赖缺失时
    会抛 :class:`AntiContentMissing`。这里补一句可操作提示后原样抛出。
    """
    try:
        client.ensure_anti()
    except AntiContentMissing as exc:
        raise AntiContentMissing(
            f"{exc}\n提示：在 platforms/pdd/pdd-anti-content 执行 npm ci 并确认 Node 可用，"
            f"或配置 PDD_ANTI_SERVICE_URL 指向 Docker 服务，"
            f"再用 python -m pdd anti capture 验证生成"
        ) from exc


# ───────────────────────────────────────────────────────────── 查询类


def list_goods(
    client: PddClient,
    *,
    page: int = 1,
    size: int = 20,
    is_onsale: int | None = 1,
    sold_out: int | None = 0,
    keyword: str | None = None,
    extra: dict[str, Any] | None = None,
) -> GoodsPage:
    """在售商品列表（vodka，需要 anti-content）。

    :param is_onsale: 1=在售，0=已下架，None=不筛
    :param sold_out: 1=已售罄，0=有货，None=不筛
    :param keyword: 商品名/编码关键词（服务端过滤，字段名 ``goods_name``）
    """
    _require_anti(client)
    body: dict[str, Any] = {
        "pre_sale_type": 4,
        "page": page,
        "out_goods_sn_gray_flag": True,
        "shipment_time_type": 3,
        "size": size,
    }
    if is_onsale is not None:
        body["is_onsale"] = is_onsale
    if sold_out is not None:
        body["sold_out"] = sold_out
    if keyword:
        body["goods_name"] = keyword
    if extra:
        body.update(extra)

    data = client.api_post(GOODS_LIST_PATH, json_body=body)
    result = data.get("result") or {}
    raw_items = result.get("goods_list") or result.get("list") or []
    return GoodsPage(
        total=int(result.get("total") or 0),
        items=[GoodsItem.from_api(item) for item in raw_items],
        session_id=str(result.get("sessionId") or ""),
    )


def list_commits(
    client: PddClient,
    *,
    start: int = 0,
    length: int = 20,
    extra: dict[str, Any] | None = None,
) -> list[CommitItem]:
    """提交单列表（glide，不需要 anti-content）。

    这个接口覆盖「草稿箱 + 审核中」的商品，是我们自己刚建壳的商品最可靠的查询处。
    参数名是 Redux-Table 风格：``start`` / ``length``（不是 page/size）。
    """
    body: dict[str, Any] = {"start": start, "length": length}
    if extra:
        body.update(extra)
    data = client.api_post(COMMIT_LIST_PATH, json_body=body)
    result = data.get("result") or {}
    return [CommitItem.from_api(item) for item in (result.get("list") or [])]


def can_edit(client: PddClient, goods_id: int) -> bool:
    """商品当前是否可编辑（``0`` 表示可以，非 0 是禁编辑原因码）。"""
    data = client.api_post(CAN_EDIT_PATH, json_body={"goods_id": int(goods_id)})
    return int(data.get("result") or 0) == 0


def latest_goods(
    client: PddClient,
    *,
    limit: int = 10,
    include_commits: bool = True,
) -> list[dict[str, Any]]:
    """按 goods_id 倒序拿「最新的几个商品」，用于取**新建商品的 ID**。

    为什么要合并两个数据源：

    - ``vodka goodsList``：**在售/已下架**的商品（按 id 倒序返回，实测）；
    - ``glide commitList``：**草稿 / 审核中**的商品 —— 刚建壳或刚提交的商品在这，
      在售列表里还看不到。

    只查其中一个都会漏：新建壳只在前者里出现，上架后在后者里出现。

    :return: ``[{"goods_id", "goods_commit_id", "goods_name", "cat_id", "state"}]``
        按 goods_id 倒序，最多 ``limit`` 条。
    """
    rows: list[dict[str, Any]] = []

    # ① 在售/下架（需要 anti-content）
    try:
        page = list_goods(client, page=1, size=max(limit, 5), is_onsale=None, sold_out=None)
    except Exception:  # noqa: BLE001 — 没 anti 也要能走草稿通道
        page = GoodsPage()
    for item in page.items:
        rows.append(
            {
                "goods_id": item.goods_id,
                "goods_commit_id": "",
                "goods_name": item.goods_name,
                "cat_id": item.cat_id,
                "state": "在售" if item.is_onsale else "已下架",
            }
        )

    # ② 草稿/审核中（不需要 anti-content）
    if include_commits:
        try:
            for commit in list_commits(client, length=max(limit, 5)):
                rows.append(
                    {
                        "goods_id": commit.goods_id,
                        "goods_commit_id": commit.goods_commit_id,
                        "goods_name": commit.goods_name,
                        "cat_id": commit.cat_id,
                        "state": commit.status_text,
                    }
                )
        except Exception:  # noqa: BLE001 — 通道失败不影响另一条
            pass

    # 同一个商品可能两边都有（刚上架），按 goods_id 去重，保留先出现的（草稿通道信息更全）
    seen: set[int] = set()
    deduped: list[dict[str, Any]] = []
    for row in rows:
        gid = int(row.get("goods_id") or 0)
        if not gid or gid in seen:
            continue
        seen.add(gid)
        deduped.append(row)

    deduped.sort(key=lambda r: r["goods_id"], reverse=True)
    return deduped[:limit]



def check_on_sale(client: PddClient, goods_id: int) -> dict[str, Any]:
    """上架前置校验：能不能上、有没有拦截原因。"""
    _require_anti(client)
    return client.api_get(ON_SALE_CHECK_PATH, params={"goods_id": int(goods_id)}) or {}


def check_off_sale(client: PddClient, goods_id: int) -> dict[str, Any]:
    """下架前置校验。"""
    _require_anti(client)
    return client.api_get(OFF_SALE_CHECK_PATH, params={"goods_id": int(goods_id)}) or {}


# ───────────────────────────────────────────────────────────── 状态变更


def _parse_state(data: dict[str, Any]) -> dict[str, Any]:
    """统一「上下架」响应：``success`` 之外，把 result 里的提示也带出来。"""
    return {
        "ok": bool(data.get("success", True)),
        "error_code": data.get("error_code"),
        "error_msg": data.get("error_msg"),
        "result": data.get("result"),
    }


def onsale(client: PddClient, goods_id: int, *, verify_risk: bool = True) -> dict[str, Any]:
    """单个商品上架。

    前端流程是「先 antiRisk/verify，再 pc/onSale」，这里照做：
    跳过 verify 仍可能成功，但一旦被风控记一次异常，后续更容易被限流。
    """
    _require_anti(client)
    if verify_risk:
        try:
            client.api_post(ANTI_RISK_VERIFY_PATH, json_body={"riskRouter": "1"})
        except (PddApiError, PddRateLimited):
            # 风控确认失败不阻断主操作：pc/onSale 自己也会校验一遍
            pass
    data = client.api_post(ON_SALE_PATH, json_body={"goodsId": int(goods_id)})
    return _parse_state(data)


def offsale(client: PddClient, goods_id: int) -> dict[str, Any]:
    """单个商品下架。"""
    _require_anti(client)
    data = client.api_post(OFF_SALE_PATH, json_body={"goodsId": int(goods_id)})
    return _parse_state(data)


def batch_onsale(client: PddClient, goods_ids: Iterable[int]) -> dict[str, Any]:
    """批量上架。前端会 ``parseInt``，这里同样转成 int。"""
    ids = [int(g) for g in goods_ids]
    if not ids:
        raise GoodsAdminError("批量上架需要至少一个商品 ID")
    _require_anti(client)
    data = client.api_post(BATCH_ON_SALE_PATH, json_body={"goodsIds": ids})
    return _parse_state(data)


def batch_offsale(client: PddClient, goods_ids: Iterable[int]) -> dict[str, Any]:
    """批量下架。"""
    ids = [int(g) for g in goods_ids]
    if not ids:
        raise GoodsAdminError("批量下架需要至少一个商品 ID")
    _require_anti(client)
    data = client.api_post(BATCH_OFF_SALE_PATH, json_body={"goodsIds": ids})
    return _parse_state(data)


def adjust_price(
    client: PddClient,
    goods_id: int,
    *,
    price: int | None = None,
    group_price: int | None = None,
    raw_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """列表内改价（金额单位：**分**）。

    ⚠️ 参数结构说明：前端调用是把一个上层对象与
    ``{need_delete_goods_commit: true, price_type}`` 合并后提交，
    真实字段集合尚未用真机抓包逐项确认（``adjust_in_list`` 对未知结构回
    「参数输入错误」）。因此本函数提供两条路：

    1. 常规调用：给 ``price`` / ``group_price``（分），按已知字段名提交；
    2. 逃生口：``raw_body`` 直接透传整包（抓包确认后按需使用）。

    改价成功后服务端会返回新的 ``goods_commit_id``，务必记下来——后续 ``submit``
    要用它，否则会报 ``610003 请先保存草稿再提交``。

    实测（2026-12-02）：这条接口对「部分字段」回「参数输入错误」。
    要真改价请用 :func:`update_price`（走 ``update_goods_commit_info``，已真机通过）。
    """
    _require_anti(client)
    body: dict[str, Any] = {"need_delete_goods_commit": True, "goods_id": int(goods_id)}
    if price is not None:
        body["price"] = int(price)
        body["price_in_yuan"] = f"{int(price) / 100:.2f}"
    if group_price is not None:
        body["group_price"] = int(group_price)
        body["group_price_in_yuan"] = f"{int(group_price) / 100:.2f}"
    if raw_body:
        body = dict(raw_body)
    data = client.api_post(ADJUST_PRICE_PATH, json_body=body)
    result = data.get("result")
    return {
        "ok": bool(data.get("success", True)),
        "goods_commit_id": (result or {}).get("goods_commit_id") if isinstance(result, dict) else None,
        "result": result,
        "error_msg": data.get("error_msg"),
    }


def update_price(
    client: PddClient,
    goods_id: int,
    goods_commit_id: str | int,
    *,
    cat_id: int,
    price: int | None = None,
    group_price: int | None = None,
    market_price: int | None = None,
    quantity: int | None = None,
    weight_g: int | None = None,
) -> dict[str, Any]:
    """改价 / 改库存（**真机已验证可用**，金额单位：分）。

    走的是 ``POST /glide/mms/goodsCommit/action/update_goods_commit_info``——
    它是**局部更新**，不会像整包 ``edit`` 那样把商品详情图冲掉。

    实测 2026-12-02：带 ``skus`` / ``groups`` / ``market_price`` 分别调用都返回
    ``result: true``。价格三档关系仍要满足平台规则：
    ``group_price > 0``、``price ≥ group_price + 100``、``market_price > price``。
    """
    from .publish.commit import update_commit_info

    extra: dict[str, Any] = {}
    if any(v is not None for v in (price, group_price, quantity, weight_g)):
        sku: dict[str, Any] = {}
        if group_price is not None:
            sku["multi_price"] = int(group_price)
            sku["multi_price_in_yuan"] = f"{int(group_price) / 100:.2f}"
        if price is not None:
            sku["price"] = int(price)
            sku["price_in_yuan"] = f"{int(price) / 100:.2f}"
        if quantity is not None:
            sku["quantity_delta"] = int(quantity)
        if weight_g is not None:
            sku["weight"] = int(weight_g)
        extra["skus"] = [sku]
    if price is not None or group_price is not None:
        # **只传一档时不能把另一档写成 0**（2026-12-07 复审 AR 提出的问题，成立）。
        #
        # 早先的写法是 ``single_price = price or 0`` / ``group_price = group_price or 0``，
        # 于是「只改拼单价」会连带把单买价发成 0，「只改单买价」会把拼单价发成 0。
        # 平台对 ``groups`` 是三档一起校验的（``group_price > 0``、
        # ``price ≥ group_price + 100``），补零必然违约。
        #
        # 正确做法：**只把调用方真正想改的档位放进请求**。
        # ``update_goods_commit_info`` 是局部更新语义（这是它相对整包 edit 的核心优势），
        # 没传的字段服务端保持原值，所以缺省那一档留空即可。
        #
        # 注意 ``skus[].price`` / ``skus[].multi_price`` 那边本来就是这个逻辑
        # （见上面 511-523 行的条件判断），只有 ``groups`` 这一处漏了。
        groups: dict[str, Any] = {}
        if price is not None:
            groups["single_price"] = int(price)
        if group_price is not None:
            groups["group_price"] = int(group_price)
        extra["groups"] = groups
    if market_price is not None:
        extra["market_price"] = int(market_price)

    data = update_commit_info(
        client,
        goods_id=int(goods_id),
        goods_commit_id=str(goods_commit_id),
        cat_id=int(cat_id),
        extra=extra,
    )
    return {"ok": bool(data.get("success", True)), "result": data.get("result"), "error_msg": data.get("error_msg")}

