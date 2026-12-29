# -*- coding: utf-8 -*-
"""商品保存与提交（``goodsCommit``）。

两个接口的分工
--------------
``POST /glide/mms/goodsCommit/action/edit``
    保存草稿 / 自动保存。**要求宽松**：只要 ``goods_id`` + ``goods_commit_id`` +
    结构合法的 JSON 就能过，业务字段可以留空。实测对 ``validate_message`` /
    ``validate_message_v2`` / ``crawlerInfo`` **零校验**（四组对照全部 success）。

``POST /glide/v2/mms/edit/commit/submit``
    正式发布。**要求严格**：缺 ``goods_commit_id`` 报「商品编辑版本号为空」，
    缺标题报「商品标题必须填写」，类目属性不完整报 ``600123``。

字段形态的两处反直觉（来自两份抓包对比）
--------------------------------------
1. **``weight`` 是两级不同单位**：商品级 ``weight`` 是 **float（kg）**，
   例 ``0.5``；SKU 级 ``skus[].weight`` 是 **int（克）**，例 ``500``。
2. **``spec`` 随 SKU 数量换类型**：单 SKU 时是空字符串 ``""``；多 SKU 时是
   对象数组 ``[{parent_id, parent_name, spec_id, spec_name, is_custom}]``。
   填错类型直接 ``4000000``（body 结构错误），不是业务校验。

标准库 / 第三方依赖
-------------------
- ``dataclasses``：把「业务要填的十几项」从 157 字段里抽出来。
- ``decimal``：分↔元换算。用 Decimal 而不是 float，避免 29.90 变成 29.899999。
- 无第三方依赖，HTTP 走 ``pdd.client``。
"""

from __future__ import annotations

# dataclass / field：草稿对象；list 默认值必须用 factory。
from dataclasses import dataclass, field

# Decimal：金额在「分」和「元字符串」之间精确换算。
from decimal import Decimal

# typing：类型标注。
from typing import Any

from ..client import PddApiError, PddClient
from ._template import build_body as _build_template_body

__all__ = [
    "COMMIT_PATH",
    "SUBMIT_PATH",
    "CREATE_PATH",
    "COPY_PATH",
    "UPDATE_INFO_PATH",
    "CommitError",
    "CreatedGoods",
    "create_goods",
    "copy_commit",
    "update_commit_info",
    "GalleryImage",
    "SpecItem",
    "Sku",
    "GoodsDraft",
    "GoodsCommit",
    "minimal_submit_body",
    "cents_to_yuan",
    "yuan_to_cents",
]

# 保存草稿 / 自动保存（宽松）。
COMMIT_PATH = "/glide/mms/goodsCommit/action/edit"
# 正式提交（严格）。
SUBMIT_PATH = "/glide/v2/mms/edit/commit/submit"
# 申请新商品 ID（body 传 {}）。
CREATE_PATH = "/glide/v2/mms/edit/commit/create_new"
# 从店内已有商品/草稿克隆一份提交单（继承图片、SKU、素材等前置数据）。
COPY_PATH = "/glide/v2/mms/edit/commit/copyGoodsCommit"
# 只改提交单的基本信息（标题/短标题等），比整包 edit 轻。
UPDATE_INFO_PATH = "/glide/mms/goodsCommit/action/update_goods_commit_info"

# 错误码 → 可操作建议。只列实测见过的。
ERROR_HINTS: dict[Any, str] = {
    3000000: "缺必填参数（多半是 goods_commit_id）",
    4000000: "body 结构/类型不对：检查 gallery 元素是否 {type:int,url,file_id}、"
             "单 SKU 的 spec 是否为空字符串、多 SKU 的 spec 是否为对象数组、"
             "商品级 weight 是否为 float(kg)、金额字段是否为整数分",
    2000000: "业务校验失败，看 error_msg 的中文原因（如 gallery.type 小于 1）",
    100027: "商品字段缺失，按 error_msg 补（如「商品标题必须填写」）",
    600123: "类目属性校验失败。实测在**状态正常的商品**上同样的属性配置能发布成功，"
            "所以多数情况不是属性写错，而是商品本身处于异常状态（曾提交空壳被驳回等）。"
            "先换 create_new 现造的新商品重试；若新商品仍报，再查该类目的属性模板",
    600114: "商品处于「编辑驳回」状态，不能更新。需要在商家后台把该商品重新编辑并"
            "提交一次解除驳回，或换一个正常状态的在售/草稿商品；接口层面改不了这个状态",
    610003: "submit 要求先成功 save 一次草稿。若 save 本身报 600114/4000000，"
            "先解决 save 的错误再提交",
    1000132: "素材中心短标题校验（读的是素材中心那条 type=4(TITLE) 记录，不是本接口的 tiny_name）。"
             "**平台侧类目要求，客户端不自动补写**：业务已确认拼多多不上短标题，pipeline 不再"
             "写 type=4，也不再有「报 1000132 就补写重试」的兜底。遇到就联系类目运营确认该"
             "类目是否强制短标题，确认要的话走人工（后台「商品素材」页补一次，或用 copyGoodsCommit "
             "从**同店已带短标题**的在售商品克隆）",
    40002: "material 相关接口的操作频控；放慢调用（≥2s）再试，别连续重试",
    600101: "copyGoodsCommit 的源提交单已过期（goods_commit_id 失效），换一个在售商品做源",
    43001: "登录态失效，重新导入 Cookie",
    48143: "anti-content 无效；本接口实测不需要它，若报此错请检查是否误传了过期值",
    40010: "接口路径不存在",
    54001: "请求过于频繁，加大调用间隔",
}


class CommitError(PddApiError):
    """商品保存/提交失败。``code`` 保留服务端原始错误码。"""

    def hint(self) -> str:
        """返回该错误码对应的处置建议（没有则空串）。

        除了按错误码查表，还会对**文案**做一次识别：平台有些校验不走稳定错误码
        （例如「商品详情图数量必须在1-100张之间」），只能靠文案判断。
        """
        message = f"{self} {self.body.get('error_msg') or ''}"
        if "详情图" in message:
            return (
                "详情图校验（真机结论，2026-12-02）：157 字段里没有可用的详情图字段——"
                "goods_desc（含完整 <p style> 格式与 CDN 地址）、detail_gallery（URL 数组/对象数组）、"
                "gallery 都已实测排除；前端 detail_gallery 由 galleries 里 type=2 派生，"
                "而 POST /glide/mms/goodsCommit/action/detail_gallery/update 纯 HTTP 回 404。"
                "前端把详情图设为必填（编辑页点保存会被校验拦住，不发请求）。"
                "当前处置：在后台编辑页给商品补一次详情图后重新 submit；"
                "或用 copyGoodsCommit 从**有详情图**的在售商品克隆"
            )
        if "拼单价格" in message or "单买价格" in message or "参考价" in message:
            return (
                "价格三档关系：multi_price(拼单价) > 0；price(单买价) ≥ 拼单价 + 100 分；"
                "market_price(参考价) > 单买价。pipeline 已自动兜底，"
                "若手写 body 请按这个关系设置"
            )
        return ERROR_HINTS.get(self.code, "")


def cents_to_yuan(cents: int) -> str:
    """分 → 元字符串，去掉无意义的小数尾巴（2990 → "29.9"，3000 → "30"）。"""
    value = (Decimal(int(cents)) / Decimal(100)).normalize()
    # normalize() 会把 30 变成 3E+1，用 format 还原成常规写法
    return format(value, "f")


def yuan_to_cents(yuan: str | float | Decimal) -> int:
    """元 → 分，四舍五入到整数分。"""
    return int((Decimal(str(yuan)) * Decimal(100)).quantize(Decimal("1")))


@dataclass(frozen=True)
class GalleryImage:
    """``gallery`` 数组里的一张图。

    ``type`` 是**整数**且最小 1（实测 ``0`` 报「最小不能小于1」，``"jpg"`` 报
    4000000）。``file_id`` 抓包里恒为 ``null``，保留字段以对齐结构。
    单图商品只影响 ``image_url``，``gallery`` 可以留空。
    """

    url: str
    type: int = 1
    file_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"url": str(self.url), "type": int(self.type), "file_id": self.file_id}


@dataclass(frozen=True)
class SpecItem:
    """多 SKU 商品的一个规格值。抓包里每条形如::

        {"parent_id": 1218, "parent_name": "款式",
         "spec_id": 182307, "spec_name": "款式A", "is_custom": 0}

    ``parent_id`` / ``spec_id`` 由类目的规格模板决定，不能自己编。
    """

    parent_id: int
    parent_name: str
    spec_id: int
    spec_name: str
    is_custom: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "parent_id": int(self.parent_id),
            "parent_name": str(self.parent_name),
            "spec_id": int(self.spec_id),
            "spec_name": str(self.spec_name),
            "is_custom": int(self.is_custom),
        }


@dataclass
class Sku:
    """一个 SKU。

    ``spec`` 留空表示单 SKU 商品（服务端要求 ``spec`` 为空字符串）；
    填了 ``SpecItem`` 列表则是多 SKU，服务端要求是对象数组。两者不能混。
    """

    price: int = 0
    multi_price: int = 0
    quantity: int = 0
    # SKU 级重量，单位【克】，整数
    weight: int = 0
    out_sku_sn: str = ""
    thumb_url: str = ""
    spec: list[SpecItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        # 单 SKU → ""；多 SKU → 对象数组。这是服务端的硬要求，不能统一成一种。
        spec: Any = [s.to_dict() for s in self.spec] if self.spec else ""
        return {
            "id": 0,
            "limit_quantity": 0,
            "out_sku_sn": self.out_sku_sn,
            "is_onsale": 1,
            "multi_price_in_yuan": cents_to_yuan(self.multi_price),
            "price_in_yuan": cents_to_yuan(self.price),
            "multi_price": int(self.multi_price),
            "price": int(self.price),
            "quantity_delta": int(self.quantity),
            "thumb_url": self.thumb_url,
            "weight": int(self.weight),
            "spec": spec,
            "oversea_sku": {},
            "sku_srv_templates": "",
            "is_sku_group_pre_sale": 0,
            "shipment_limit_second_list": [],
            "sku69_code": "",
        }


@dataclass
class GoodsDraft:
    """业务侧关心的商品字段。其余字段由模板补默认值。

    金额一律用**分**（整数）传入；``weight`` 用 **kg**（float）；
    SKU 级重量用**克**（int）。
    """

    # ── 定位（必填）───────────────────────────────────────────────
    goods_id: int
    goods_commit_id: str

    # ── 基本信息 ─────────────────────────────────────────────────
    goods_name: str = ""
    tiny_name: str = ""
    goods_desc: str = ""
    warm_tips: str = ""

    # ── 类目 ─────────────────────────────────────────────────────
    cat_id: int = 0
    cat_ids: list[int] = field(default_factory=list)
    cats: list[str | None] = field(default_factory=list)
    propertys_tid: int = 0
    goods_properties: list[dict[str, Any]] = field(default_factory=list)

    # ── 素材 ─────────────────────────────────────────────────────
    image_url: str = ""
    gallery: list[GalleryImage] = field(default_factory=list)
    # 详情图楼层（body 字段 ``decorationDetail``）。每项是
    # ``pdd.decorate.image_floor()`` 的产物，形状逐字段对齐前端抓包。
    # 抓包实证（2026-12-05）：保存草稿的 ``goodsCommit/action/edit`` body 里
    # **就带这个数组**，不必再单独调 ``decoration/commit/save``。
    # 它是动态楼层，所以不在 ``BASE_BODY`` 的 157 个固定字段里。
    decoration_detail: list[dict[str, Any]] = field(default_factory=list)
    # 详情页预览链接（``decorationPreview``）：保存后平台回填，新商品传空即可。
    decoration_preview: str = ""
    # 白底图（body 字段 ``prefillWhitePic``）。素材包「白底图」目录里那一张，
    # 上传图床后写这里；平台 ``create_new`` 也会预填一张默认白底图，但用户
    # 自己传的才是想要的那张。注意它不在 ``BASE_BODY`` 的 157 个固定字段里，
    # 由 ``build_body`` 直接塞进 overrides（``build_body`` 是 loop 赋值，能加新键）。
    #
    # **这张图就是影刀流程里的「辅助图」**：影刀 `process52` 最后一步
    # 「上传文件[基本信息-辅助图-本地上传 | 辅助图路径]」传的就是白底图，
    # 纯接口侧的对应字段是 `prefillWhitePic`，不是另外再传一张。
    prefill_white_pic: str = ""

    # ── 服务承诺 ─────────────────────────────────────────────────
    # 商品发布页上「正品发票 / 每申请单必开 / 7 天无理由」这三项是**本地状态**：
    # 点勾选框不发任何请求，攒到下一次 `goodsCommit/action/edit` 才整包回传。
    # 所以纯接口侧必须在 body 里显式带上，否则平台按自己的默认值处理。
    #
    # 默认值取自影刀真实报文（goods_id=1037208854639），三项都是「开」：
    #   invoice_status = 1   正品发票
    #   invoice_mode   = 2   每申请单必开
    #   is_refundable  = 1   7 天无理由
    #
    # 需要单独关某项时传这个 dict 覆盖，例如某些类目不允许开票：
    #   GoodsDraft(..., service_promise={"invoice_status": 0})
    # 键不存在时回落到上面三个默认值。
    service_promise: dict[str, Any] = field(default_factory=dict)

    # ── 价格与库存 ───────────────────────────────────────────────
    market_price: int = 0
    # 商品级重量，单位 kg（float）
    weight: float = 0.0
    out_goods_sn: str = ""
    # 不传则用模板里的单 SKU 空骨架
    skus: list[Sku] = field(default_factory=list)

    # ── 物流 ─────────────────────────────────────────────────────
    cost_template_id: int = 0
    shipment_limit_second: int = 172800
    # 是否默认运费模板（抓包可发布版为 1）
    is_default_template_id: int = 0


@dataclass(frozen=True)
class CreatedGoods:
    """``create_new`` 返回的新商品定位信息。

    实测响应::

        {"success": true, "error_code": 1000000,
         "result": {"goods_commit_id": 207241338050,
                    "goods_sn": null,
                    "goods_id": 1034788762015}}

    注意 ``goods_commit_id`` 返回的是**整数**，而 ``edit`` / ``submit`` 的请求体里
    服务端按**字符串**收（抓包为 ``"207229071365"``）。``GoodsDraft`` 会自动
    ``str()``，所以直接把这里的 int 传进去没问题。
    """

    goods_id: int
    goods_commit_id: int
    goods_sn: str | None = None


def create_goods(client: PddClient) -> CreatedGoods:
    """申请一个新的商品 ID（``create_new``，请求体为空对象）。

    这是发布链路的第一步：先拿到 ``goods_id`` + ``goods_commit_id``，再用
    ``GoodsCommit.save()`` 填内容，最后 ``submit()`` 发布。

    只改 ``pdd/`` 下的文件时也要注意：这个接口会真的在店铺里建一条商品记录
    （空草稿），建了就要么发布、要么去后台删掉。
    """
    try:
        data = client.api_post(CREATE_PATH, json_body={})
    except PddApiError as exc:
        raise CommitError(
            str(exc),
            code=getattr(exc, "code", None),
            body=getattr(exc, "body", None),
            status_code=getattr(exc, "status_code", None),
        ) from exc

    result = (data or {}).get("result") or {}
    goods_id = result.get("goods_id")
    commit_id = result.get("goods_commit_id")
    if not goods_id or not commit_id:
        raise CommitError(
            "create_new 响应里没有 goods_id / goods_commit_id",
            body=data if isinstance(data, dict) else {},
        )
    return CreatedGoods(
        goods_id=int(goods_id),
        goods_commit_id=int(commit_id),
        goods_sn=result.get("goods_sn"),
    )


def copy_commit(
    client: PddClient,
    source_goods_id: int,
    source_goods_commit_id: str | int | None = None,
) -> CreatedGoods:
    """从店内已有商品克隆一份提交单（``copyGoodsCommit``）。

    为什么需要它：``create_new`` 建出来的是一条空壳，图片、SKU、素材中心记录都是空的；
    而平台在 ``submit`` 时会校验「素材中心短标题」等前置数据（报 ``1000132``）。
    从**已上架的同类商品**克隆可以把这些都继承过来，再改名/改价即可发布——
    这也是社区已验证的路径（参考 aginxbrowser 的 pinduoduo-publish 流程）。

    注意：``source_goods_commit_id`` 会过期（报 ``600101 记录已过期``），
    所以源商品最好是最近还在售的；拿不到 commit_id 时只传 goods_id 也行。
    """
    body: dict[str, Any] = {"goods_id": int(source_goods_id)}
    if source_goods_commit_id not in (None, ""):
        body["goods_commit_id"] = str(source_goods_commit_id)
    try:
        data = client.api_post(COPY_PATH, json_body=body)
    except PddApiError as exc:
        raise CommitError(
            str(exc),
            code=getattr(exc, "code", None),
            body=getattr(exc, "body", None),
            status_code=getattr(exc, "status_code", None),
        ) from exc

    result = (data or {}).get("result") or {}
    goods_id = result.get("goods_id")
    commit_id = result.get("goods_commit_id")
    if not goods_id or not commit_id:
        raise CommitError(
            "copyGoodsCommit 响应里没有 goods_id / goods_commit_id",
            body=data if isinstance(data, dict) else {},
        )
    return CreatedGoods(
        goods_id=int(goods_id),
        goods_commit_id=int(commit_id),
        goods_sn=result.get("goods_sn"),
    )


def update_commit_info(
    client: PddClient,
    *,
    goods_id: int,
    goods_commit_id: str | int,
    cat_id: int,
    goods_name: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """只改提交单的基本信息（``update_goods_commit_info``）。

    比整包 ``edit`` 轻：``submit`` 报「标题/短标题」类错误时，用它改完再提交，
    不用把 157 个字段全量回传（少一次整包覆盖的风险）。

    实测要求：``cat_id`` 必填；**不要**带 ``out_goods_sn``（会触发更严的「类目信息为空」校验）。
    """
    body: dict[str, Any] = {
        "goods_id": int(goods_id),
        "goods_commit_id": str(goods_commit_id),
        "cat_id": int(cat_id),
    }
    if goods_name:
        body["goods_name"] = str(goods_name)
    if extra:
        body.update({k: v for k, v in extra.items() if k != "out_goods_sn"})
    try:
        data = client.api_post(UPDATE_INFO_PATH, json_body=body)
    except PddApiError as exc:
        raise CommitError(
            str(exc),
            code=getattr(exc, "code", None),
            body=getattr(exc, "body", None),
            status_code=getattr(exc, "status_code", None),
        ) from exc
    return data if isinstance(data, dict) else {"result": data}


def _service_promise(draft: GoodsDraft) -> dict[str, Any]:
    """取服务承诺的实际取值：``draft.service_promise`` 覆盖默认的「三项全开」。

    单独抽成函数是为了让 ``build_body`` 里那三行赋值保持一行一个字段的可读性，
    同时把「默认值写在哪、怎么覆盖」的语义收在一个地方。

    默认值来自影刀真实报文（``goods_id=1037208854639`` 的
    ``goodsCommit/action/edit``）：三项在报文里都是「开」。
    """
    return dict(getattr(draft, "service_promise", None) or {})


def build_body(draft: GoodsDraft) -> dict[str, Any]:
    """把 ``GoodsDraft`` 组装成完整的 157 字段请求体。

    只覆盖业务字段，其余从模板补——该接口是整包回传语义，少传字段会被当成
    「把该字段清空」处理。
    """
    skus = [s.to_dict() for s in draft.skus] if draft.skus else None

    overrides: dict[str, Any] = {
        "goods_id": int(draft.goods_id),
        "goods_commit_id": str(draft.goods_commit_id),
        "goods_name": draft.goods_name,
        "tiny_name": draft.tiny_name,
        "goods_desc": draft.goods_desc,
        "warm_tips": draft.warm_tips,
        "cat_id": int(draft.cat_id),
        "cat_ids": list(draft.cat_ids),
        "cats": list(draft.cats),
        "propertys_tid": int(draft.propertys_tid),
        "image_url": draft.image_url,
        "gallery": [img.to_dict() for img in draft.gallery],
        "market_price": int(draft.market_price),
        "market_price_in_yuan": cents_to_yuan(draft.market_price),
        # 商品级 weight 是 float(kg)，不是字符串
        "weight": float(draft.weight),
        "out_goods_sn": draft.out_goods_sn,
        "cost_template_id": int(draft.cost_template_id),
        "shipment_limit_second": int(draft.shipment_limit_second),
        "shipment_limit_second_origin_value": int(draft.shipment_limit_second),
        "is_default_template_id": int(draft.is_default_template_id),
        # ── 服务承诺（2026-12-07 按杰哥要求写死）──────────────────────
        # 这三个字段在商品发布页是对勾选框 / 单选框，**点了不发请求**，
        # 状态攒着等下一次 `goodsCommit/action/edit` 整包回传——所以只能在这一层写。
        #
        # 取值来源：影刀跑出来的真实报文（goods_id=1037208854639）
        #   "invoice_status": 1   正品发票 勾选 = 1
        #   "invoice_mode":   2   每申请单必开 = 2
        #   "is_refundable":  1   7 天无理由 开启 = 1
        #
        # 不写会怎样：走平台默认值。那份报文里三个都是「开」的，而我们先前一个
        # 都没传，上架出来的商品与影刀跑的**不是同一个东西**（少「正品发票」标识、
        # 少 7 天无理由承诺），详情页展示和售后口径都会变。
        #
        # 要临时关掉某一项（比如某些类目不允许开发票），在 payload 里给
        # ``service_promise={"invoice_status": 0, ...}`` 覆盖即可。
        "invoice_status": int(_service_promise(draft).get("invoice_status", 1)),
        "invoice_mode": int(_service_promise(draft).get("invoice_mode", 2)),
        "is_refundable": int(_service_promise(draft).get("is_refundable", 1)),
    }
    # 属性数组**无条件覆盖**（2026-12-07 修）：BASE_BODY 里原带的 5 条
    # ``goods_properties`` 是抓包样品（品牌「哇爱」、材质「冰丝(粘胶纤维)」，
    # template_pid 属于婴童尿裤类目）。原来只在非空时才覆盖，于是「该类目确实
    # 没有属性」或「属性映射没命中」的商品会把样品属性原样发出去 —— 错品牌 +
    # 别的类目的 template_pid。空列表就写空列表。
    overrides["goods_properties"] = [dict(item) for item in draft.goods_properties]
    if skus is not None:
        overrides["skus"] = skus
    # 详情图楼层：抓包里 body 直接带 ``decorationDetail``（动态数组，不在
    # BASE_BODY 的 157 个固定字段里）。有楼层才覆盖；空数组保持模板默认，
    # 避免把已有商品的详情图整包清掉。
    if draft.decoration_detail:
        overrides["decorationDetail"] = [dict(floor) for floor in draft.decoration_detail]
        overrides["decorationPreview"] = draft.decoration_preview or ""
    # 白底图不在 BASE_BODY 的 157 个固定字段里，但抓包证明前端会传。
    # build_body 是 `body[key] = value` 的逐键赋值，能加新键。
    if draft.prefill_white_pic:
        overrides["prefillWhitePic"] = draft.prefill_white_pic
    return _build_template_body(overrides)


def minimal_submit_body(
    body: dict[str, Any],
    *,
    is_onsale: bool = True,
    crawler_info: str = "",
) -> dict[str, Any]:
    """把整包 edit body 裁成 ``commit/submit`` 真正要的 6 个字段。

    **为什么不能直接拿 157 字段去 submit**（2026-12-07 抓包对照）

    前端点「提交」时，``/glide/v2/mms/edit/commit/submit`` 的 body 只有::

        {
          "goods_commit_id": "208155199979",
          "goods_id": 1039372408265,
          "is_onsale": true,
          "third_type": 0,
          "if_allow_submit_mall_checking": true,
          "crawlerInfo": "<与 anti-content 头相同的串>"
        }

    而 ``/glide/mms/goodsCommit/action/edit`` 才是 157 字段的整包回传。
    两个接口职责不同：edit 负责「把表单存下来」，submit 负责「按已存的单子提交」。

    早先我们把同一份 157 字段 body 同时发给两个接口。多带的字段里
    ``check_status`` / ``is_draft`` 这类**状态位**会被服务端当成本次操作要写的值，
    于是 submit 阶段又把商品状态改了一遍——提交后状态不对，但接口回 success=true，
    排查时没有任何线索。

    :param body: ``build_body`` 产出的整包 body（取 id 和 third_type 用）
    :param is_onsale: **是不是「真发布」**。这个字段直接决定提交后的商品状态：

        - ``True``  → 发布上架（2026-12-08 手动点击抓包确认：用户点「发布」时传 true）
        - ``False`` → 只提交成草稿/待审，商品留在后台不进审核队列

        早先默认传 ``False``（当时以为「提交 = 提交审核」），结果上架流程跑完全程、
        ``submitted=true``，但店里商品一直停在草稿态——手动去后台点「发布」
        立刻就能上。**所以默认值改成 True**。

    :param crawler_info: 抓包里 ``crawlerInfo`` 与请求头 ``anti-content`` **完全一致**。
        不传也能过（服务端不校验），对齐前端时把当前 anti-content 传进来。
    """
    result: dict[str, Any] = {
        "goods_commit_id": str(body.get("goods_commit_id") or ""),
        "goods_id": int(body.get("goods_id") or 0),
        "is_onsale": bool(is_onsale),
        "third_type": int(body.get("third_type") or 0),
        "if_allow_submit_mall_checking": True,
    }
    if crawler_info:
        result["crawlerInfo"] = crawler_info
    return result


class GoodsCommit:
    """商品保存/提交客户端。

    用法::

        from pdd import PddClient
        from pdd.publish.commit import GoodsCommit, GoodsDraft, Sku, GalleryImage

        gc = GoodsCommit(PddClient())
        gc.client.load_session()
        draft = GoodsDraft(goods_id=123, goods_commit_id="456",
                           goods_name="测试商品", weight=0.5,
                           skus=[Sku(price=2990, quantity=1000, weight=500)])
        gc.save(draft)
    """

    def __init__(self, client: PddClient) -> None:
        self.client = client

    # ------------------------------------------------------------ 组装

    @staticmethod
    def body_of(draft: GoodsDraft) -> dict[str, Any]:
        """``GoodsDraft`` → 完整请求体（不发送）。"""
        return build_body(draft)

    # ------------------------------------------------------------ 保存

    def save(self, draft: GoodsDraft) -> dict[str, Any]:
        """保存草稿（edit）。结构合法 + 两个定位字段就够，业务字段可为空。"""
        return self.save_body(build_body(draft))

    def save_body(self, body: dict[str, Any]) -> dict[str, Any]:
        """原样提交一份已拼好的 body；高级用法，绕过 ``GoodsDraft``。"""
        self._check_body(body)
        try:
            data = self.client.api_post(COMMIT_PATH, json_body=body)
        except PddApiError as exc:
            raise self._wrap(exc) from exc
        return data if isinstance(data, dict) else {"result": data}

    # ------------------------------------------------------------ 提交

    def submit(self, body: dict[str, Any]) -> dict[str, Any]:
        """正式发布（v2 submit）。

        同一份 body 先过 ``save`` 也可能成功、到这里才被逐项挑错，所以它适合当
        「发布前校验闸门」：报什么错就补什么字段。
        """
        self._check_body(body)
        try:
            data = self.client.api_post(SUBMIT_PATH, json_body=body)
        except PddApiError as exc:
            raise self._wrap(exc) from exc
        return data if isinstance(data, dict) else {"result": data}

    # ------------------------------------------------------------ 校验

    @staticmethod
    def _check_body(body: dict[str, Any]) -> None:
        """提交前的本地结构校验：只查会触发 4000000 的那几类，省一次网络往返。"""
        if not isinstance(body, dict):
            raise CommitError("body 必须是 dict", code="LOCAL")
        if not body.get("goods_id"):
            raise CommitError("缺少 goods_id", code="LOCAL")
        if not body.get("goods_commit_id"):
            raise CommitError("缺少 goods_commit_id（服务端称「商品编辑版本号」）", code="LOCAL")

        # 商品级 weight 必须是数字（float），字符串会 4000000
        weight = body.get("weight")
        if weight is not None and not isinstance(weight, (int, float)):
            raise CommitError(
                f"weight（商品级）必须是数字，单位 kg，如 0.5；收到 {weight!r}",
                code="LOCAL",
            )

        gallery = body.get("gallery")
        if gallery:
            if not isinstance(gallery, list):
                raise CommitError("gallery 必须是数组", code="LOCAL")
            for i, item in enumerate(gallery):
                if not isinstance(item, dict):
                    raise CommitError(
                        f"gallery[{i}] 必须是对象 {{'type': 1, 'url': '...'}}，"
                        f"收到 {type(item).__name__}（字符串数组会 4000000）",
                        code="LOCAL",
                    )
                if not isinstance(item.get("type"), int):
                    raise CommitError(
                        f"gallery[{i}].type 必须是整数且 ≥1，收到 {item.get('type')!r}",
                        code="LOCAL",
                    )
                if int(item["type"]) < 1:
                    raise CommitError(f"gallery[{i}].type 最小为 1", code="LOCAL")
                if not item.get("url"):
                    raise CommitError(f"gallery[{i}].url 为空", code="LOCAL")

        for i, sku in enumerate(body.get("skus") or []):
            spec = sku.get("spec")
            # 单 SKU：spec 必须是空字符串
            if isinstance(spec, str):
                if spec:
                    raise CommitError(
                        f"skus[{i}].spec 单 SKU 时必须为空字符串，收到 {spec!r}",
                        code="LOCAL",
                    )
            # 多 SKU：spec 必须是规格对象数组
            elif isinstance(spec, list):
                if not spec:
                    raise CommitError(
                        f"skus[{i}].spec 是空数组；单 SKU 请用空字符串 \"\"，"
                        "多 SKU 请填 [{parent_id, parent_name, spec_id, spec_name}]",
                        code="LOCAL",
                    )
                for j, item in enumerate(spec):
                    if not isinstance(item, dict):
                        raise CommitError(
                            f"skus[{i}].spec[{j}] 必须是对象", code="LOCAL"
                        )
                    for key in ("parent_id", "spec_id", "spec_name"):
                        if item.get(key) in (None, ""):
                            raise CommitError(
                                f"skus[{i}].spec[{j}].{key} 缺失或为空", code="LOCAL"
                            )
            else:
                raise CommitError(
                    f"skus[{i}].spec 类型非法：单 SKU 用 \"\"，多 SKU 用对象数组；"
                    f"收到 {type(spec).__name__}",
                    code="LOCAL",
                )

    @staticmethod
    def _wrap(exc: PddApiError) -> CommitError:
        """把底层 ``PddApiError`` 转成带处置建议的 ``CommitError``。"""
        return CommitError(
            str(exc),
            code=getattr(exc, "code", None),
            body=getattr(exc, "body", None),
            status_code=getattr(exc, "status_code", None),
        )
