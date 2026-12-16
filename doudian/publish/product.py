"""抖店商品上架流程（只编排业务步骤；Cookie/风控参数由影刀注入）。

职责边界
--------
- **影刀**：浏览器登录、采集 Cookie、`msToken` / `a_bogus` /
  `x-secsdk-csrf-token`（及可选 `__token`）；素材上传也可由影刀完成。
- **本模块**：按发布页顺序调用商品接口，拼 ``publish_id`` / ``goods_category`` /
  ``getSchema`` / ``addWithSchema`` 等。

完整链路说明见同目录 ``PUBLISH_FLOW.md``。

抓包对齐（ffa/g/create）
------------------------
- POST ``/product/img/batchupload``（发布页主图/详情图；multipart）
- POST ``/product/tproduct/submitPredictTask``
- POST ``/product/tproduct/getSchema``（需风控，否则常空包）
- GET ``/freight/template/getFreightTemplateList``（店内运费模板列表）
- POST ``/product/tproduct/refetchSchema?action=``（运费下拉等同步回填）
- POST ``/product/tproduct/asyncRefetchSchema?action=``（尺码图 AI 等）
- GET/POST ``/product/tproduct/getAsyncRefetchSchema?action=&task_id=``（轮询）
- POST ``/product/tproduct/addWithSchema?check_status=``
- POST ``/shopuser/material/upload_image``（素材中心备选；``_bid=ffa-material``）

知识点
------
- publish_id：``{shop_id}{毫秒时间戳}``
- schema.model 里价格在 ``sku_detail[].price`` / ``market_price``；
  类目在 ``goods_category``；主图在 ``pic[{url}]``
- 业务成败看 JSON ``code``/``st``；HTTP 200 空包 ≈ 缺 a_bogus
- batchupload 成功时 ``data`` 为 CDN URL **字符串数组**
- 接口单次最多 10 张；本包默认**一张一张**上传，张间随机间隔 3–6 秒（防风控）
"""

from __future__ import annotations

# json：multipart 里的 extra 字段是 JSON 字符串。
import json

# mimetypes：按扩展名猜 Content-Type（jpg/png）。
import mimetypes

# os：读 DOUDIAN_UPLOAD_INTERVAL_* 传图间隔。
import os

# random：前端临时规格 ID 后缀；传图张间抖动。
import random

# time：拼 publish_id / 临时规格 ID；传图间隔 sleep。
import time

# uuid：新建 SKU 临时 id（对齐前端 uuid 形）。
import uuid

# Path：本地图片上传。
from pathlib import Path

# typing：请求体 / 响应；上传回调。
from typing import Any, Callable

from ..client import DoudianClient


class ProductApiError(Exception):
    """商品接口业务失败（HTTP 可能仍是 200）。"""

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        body: dict | None = None,
        path: str | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.body = body or {}
        self.path = path


def make_publish_id(shop_id: str | int, *, ts_ms: int | None = None) -> str:
    """生成 publish_id：``{shop_id}{毫秒时间戳}``（对齐发布页抓包）。"""
    ms = ts_ms if ts_ms is not None else int(time.time() * 1000)
    return f"{shop_id}{ms}"


def shop_id_from_client(client: DoudianClient) -> str | None:
    """从 Cookie ``ecom_gray_shop_id`` 读店铺 ID（同名多域时安全读取）。"""
    return client.get_cookie("ecom_gray_shop_id")


def build_goods_category_value(
    *,
    first_cid: int | str,
    second_cid: int | str,
    third_cid: int | str,
    first_cname: str = "",
    second_cname: str = "",
    third_cname: str = "",
    fourth_cid: int | str = 0,
    fourth_cname: str = "",
    category_leaf_id: int | str | None = None,
) -> dict[str, Any]:
    """组装 schema.model.goods_category 的 value（对齐前端 eL 结构）。"""
    leaf = category_leaf_id
    if leaf is None:
        leaf = fourth_cid if int(fourth_cid or 0) else third_cid
    return {
        "first_cid": int(first_cid),
        "second_cid": int(second_cid),
        "third_cid": int(third_cid),
        "fourth_cid": int(fourth_cid or 0),
        "first_cname": first_cname,
        "second_cname": second_cname,
        "third_cname": third_cname,
        "fourth_cname": fourth_cname or "",
        "category_leaf_id": int(leaf),
    }


def goods_category_from_resolve(resolved: dict[str, Any]) -> dict[str, Any]:
    """把 ``resolve_category_by_names`` 的结果转成 goods_category value。"""
    path = resolved.get("path") or []
    by_level: dict[int, dict[str, Any]] = {}
    for node in path:
        lv = node.get("level")
        if lv is not None:
            by_level[int(lv)] = node
    # search 回退结果带 first_cid 等
    raw = resolved.get("raw") or {}
    first = by_level.get(1) or {}
    second = by_level.get(2) or {}
    third = by_level.get(3) or {}
    fourth = by_level.get(4) or {}
    return build_goods_category_value(
        first_cid=raw.get("first_cid") or first.get("id") or 0,
        second_cid=raw.get("second_cid") or second.get("id") or 0,
        third_cid=raw.get("third_cid") or third.get("id") or resolved.get("category_id"),
        fourth_cid=raw.get("fourth_cid") or fourth.get("id") or 0,
        first_cname=str(raw.get("first_name") or first.get("name") or ""),
        second_cname=str(raw.get("second_name") or second.get("name") or ""),
        third_cname=str(raw.get("third_name") or third.get("name") or ""),
        fourth_cname=str(raw.get("fourth_name") or fourth.get("name") or ""),
        category_leaf_id=resolved.get("category_leaf_id") or resolved.get("category_id"),
    )


def _frontend_spec_id() -> str:
    """前端生成的规格临时 ID（长数字串）；新建时服务端会落库换真 ID。"""
    return str(int(time.time() * 1000) * 1000 + random.randint(100, 999))


def build_spec_detail(
    *,
    spec_name: str = "规格",
    values: list[str],
    value_images: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """构造新建用 ``spec_detail`` + 对应 ``spec_detail_ids`` 列表。

    对齐影刀成功包：规格图写在 ``spec_values[].img_url``，不写 ``sku_detail.sku_pic``
    （部分类目写 sku_pic 会返回 10013）。
    返回 ``(spec_detail_value, [每个规格值的 id])``。
    """
    if not values:
        raise ValueError("values 不能为空")
    images = value_images or {}
    spec_id = _frontend_spec_id()
    spec_values = []
    for name in values:
        item: dict[str, Any] = {"id": _frontend_spec_id(), "name": name}
        url = str(images.get(name) or "").strip()
        if url:
            item["img_url"] = url
        spec_values.append(item)
    value_ids = [str(v["id"]) for v in spec_values]
    spec_block = {
        "id": spec_id,
        "name": spec_name,
        "spec_values": spec_values,
        "invalid": False,
    }
    default_block = {
        "is_default": True,
        "id": _frontend_spec_id(),
        "name": "默认",
        "spec_values": [{"id": _frontend_spec_id(), "name": "默认"}],
    }
    return [spec_block, default_block], value_ids


def build_sku_detail(
    *,
    price: str | float | int,
    stock: int,
    spec_detail_ids: list[str] | None = None,
    sku_pic: list[str] | None = None,
    for_create: bool = True,
    extra: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """构造 ``sku_detail`` 列表（价格为元字符串，如 ``\"1\"``）。

    - **新建**（``for_create=True``，对齐 addWithSchema）：
      ``stock_info.stock_num`` + 前端临时 ``id`` + ``sku_status``。
    - **简写**（``for_create=False``）：保留早期 ``price``+``stock`` 扁平字段。
    - ``previewDetail`` 里价格是**分**；提交体是**元字符串**。
    """
    if for_create:
        # uuid 形临时 id（抓包示例：35ac004c8d50-64bcc9-9d1d41ae2db7）
        row: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "stock_info": {"stock_num": int(stock)},
            "sku_status": True,
            "confirm_no_barcode": False,
            "price": str(price),
        }
        if spec_detail_ids is not None:
            row["spec_detail_ids"] = list(spec_detail_ids)
    else:
        row = {
            "price": str(price),
            "stock": int(stock),
        }
        if spec_detail_ids is not None:
            row["spec_detail_ids"] = list(spec_detail_ids)
    if sku_pic is not None:
        row["sku_pic"] = list(sku_pic)
    if extra:
        row.update(extra)
    return [row]


def yuan_to_fen(yuan: str | float | int) -> int:
    """元 → 分（对齐 previewDetail 整数价）。``\"99.00\"`` → ``9900``。"""
    return int(round(float(yuan) * 100))


def fen_to_yuan(fen: int | str) -> str:
    """分 → 元字符串。``5900`` → ``\"59.00\"``。"""
    return f"{int(fen) / 100:.2f}"


def build_pic_value(urls: list[str]) -> list[dict[str, str]]:
    """图片列表内层：``[{url}]``（再交给 ``wrap_schema_field``）。"""
    return [{"url": u} for u in urls if u]


def wrap_schema_field(value: Any) -> dict[str, Any]:
    """前端 schema 约定：每个表单项是 ``{ "value": ... }``，不是裸值。

    抓包 ``editWithSchema`` 里 ``title`` / ``pic`` / ``freight_id`` 等皆如此。
    若已经是带 ``value`` 键的对象则原样返回，避免二次包装。
    """
    if isinstance(value, dict) and "value" in value and len(value) == 1:
        return value
    return {"value": value}


def wrap_schema_model(flat: dict[str, Any]) -> dict[str, Any]:
    """把扁平 model 逐字段包成 ``{field: {value}}``（对齐提交体）。"""
    return {key: wrap_schema_field(val) for key, val in flat.items()}


# 提交体顶层 ``context`` 只带身份/会话字段；``gray_components`` 这类大列表留在
# ``schema.context`` 里（影刀抓包就是「schema.context 全量 + 顶层精简」两个版本）。
TOP_LEVEL_CONTEXT_KEYS: tuple[str, ...] = (
    "ability",
    "biz_identity",
    "business_code",
    "capability_codes",
    "category_id",
    "fast_publish_type",
    "feature",
    "identity_extension",
    "model_type",
    "n_token",
    "operation_list",
    "operation_type",
    "product_id",
    "shop_id",
    "token",
    "version",
)


def extract_schema_context(get_schema_body: dict[str, Any]) -> dict[str, Any]:
    """从 getSchema 响应取出可塞进 addWithSchema 的 ``context``（全量）。

    为什么保留 ``gray_components``
    ---------------------------
    影刀成功包的 ``schema.context.gray_components`` 有 ~150 个组件名（含
    ``detail_prettify_uri`` / ``qualification`` / ``support_c_preview`` 等）。
    它相当于告诉后端“这次提交涉及哪些表单组件”，后端据此决定校验范围。
    我们早期为了减小 body 把它丢了，等于把商品声明成“精简表单”，
    审核侧就会按另一套更严的规则判「数据异常」。

    顶层 ``context`` 的精简由 ``DoudianClient._build_schema_submit_payload``
    用 ``TOP_LEVEL_CONTEXT_KEYS`` 完成，所以这里可以放心给全量。
    """
    data = get_schema_body.get("data") or get_schema_body
    ctx = data.get("context") if isinstance(data, dict) else None
    if not isinstance(ctx, dict):
        raise ProductApiError("getSchema 响应缺少 data.context", body=get_schema_body)
    keep = (
        "ability",
        "biz_identity",
        "business_code",
        "capability_codes",
        "category_id",
        "fast_publish_type",
        "feature",
        "gray_components",
        "identity_extension",
        "model_type",
        "n_token",
        "operation_list",
        "operation_type",
        "product_id",
        "shop_id",
        "token",
        "version",
    )
    return {k: ctx[k] for k in keep if k in ctx}


def list_category_property_defs(
    get_schema_body: dict[str, Any],
    *,
    required_only: bool = False,
) -> list[dict[str, Any]]:
    """解析 getSchema 里 ``category_properties.items`` 为简明属性表。

    每项含：``id`` / ``label`` / ``required`` / ``ui_type`` / ``options``
    （options 为 ``[{value_id, value_name}]``）。
    """
    data = get_schema_body.get("data") or get_schema_body
    model = (data.get("model") or {}) if isinstance(data, dict) else {}
    props = model.get("category_properties") or {}
    items = props.get("items") or []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if required_only and not item.get("required"):
            continue
        additions = item.get("additions") or {}
        options_raw = item.get("options") or []
        options = [
            {
                "value_id": str(o.get("value_id", "")),
                "value_name": str(o.get("value_name", "")),
            }
            for o in options_raw
            if isinstance(o, dict)
        ]
        # additions 原样保留：面料等度量属性要靠 measure_templates 拼 measure_info。
        out.append(
            {
                "id": str(item.get("id", "")),
                "label": str(item.get("label") or ""),
                "required": bool(item.get("required")),
                "ui_type": str(additions.get("ui_type") or ""),
                "diy_type": additions.get("diy_type"),
                "options": options,
                "additions": additions if isinstance(additions, dict) else {},
            }
        )
    return out


def schema_prefilled_properties(
    get_schema_body: dict[str, Any],
) -> dict[str, list[dict[str, Any]]]:
    """取出 getSchema 里平台**已预填**的类目属性（``{属性ID: [值行]}``）。

    为什么需要它
    -----------
    影刀 RPA 的做法是“读发布页表单当前值再整体提交”，而发布页打开时
    平台会按标题/图片/类目给出预填属性（常见于「手口专用」「棉柔亲肤」
    「无护翼」这类重点属性）。所以影刀包里这些属性是有的，我们只映射
    飞书「上架属性」，就少了它们——审核侧会按“重点属性缺失”判数据异常。

    这里只做“照抄平台自带值”，不做任何猜测：只有 getSchema 明确下发了
    值才返回，没下发就是空 dict，调用方无需特殊处理。

    兼容两种响应形态：
    - ``model.category_properties.value`` → ``{"375": [{"value_id","value_name"}]}``
    - ``model.category_properties.items[].value`` → 每项自带 ``value`` 列表
    """
    data = get_schema_body.get("data") or get_schema_body
    model = (data.get("model") or {}) if isinstance(data, dict) else {}
    props = model.get("category_properties") or {}
    if not isinstance(props, dict):
        return {}

    out: dict[str, list[dict[str, Any]]] = {}

    # 形态 1：整体 value 就是 {pid: [值行]}
    whole = props.get("value")
    if isinstance(whole, dict):
        for pid, rows in whole.items():
            cleaned = _clean_property_rows(rows)
            if cleaned:
                out[str(pid)] = cleaned

    # 形态 2：每个 item 自带 value
    items = props.get("items")
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or "").strip()
            cleaned = _clean_property_rows(item.get("value"))
            if pid and cleaned and pid not in out:
                out[pid] = cleaned
    return out


def _clean_property_rows(rows: Any) -> list[dict[str, Any]]:
    """把 schema 下发的值行规整成可提交的最小结构（丢掉空值与纯占位）。"""
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("value_name") or "").strip()
        if not name:
            continue
        value_id = row.get("value_id")
        item: dict[str, Any] = {
            "value_id": "" if value_id is None else str(value_id),
            "value_name": name,
        }
        if isinstance(row.get("measure_info"), dict) and row["measure_info"]:
            item["measure_info"] = row["measure_info"]
        if row.get("diy_type") not in (None, ""):
            item["diy_type"] = row["diy_type"]
        out.append(item)
    return out


def schema_default_values(get_schema_body: dict[str, Any]) -> dict[str, Any]:
    """收集 getSchema ``model.*.value`` 非空默认值（已是裸 value，未再包一层）。"""
    data = get_schema_body.get("data") or get_schema_body
    model = (data.get("model") or {}) if isinstance(data, dict) else {}
    defaults: dict[str, Any] = {}
    for key, field in model.items():
        if not isinstance(field, dict) or "value" not in field:
            continue
        val = field.get("value")
        if val in (None, "", [], {}):
            continue
        defaults[key] = val
    return defaults


def build_description_html(image_urls: list[str]) -> str:
    """详情图 → 简单 HTML（对齐抓包 description：一串 ``<img>``）。

    完整装修会先走 ``formatPrettifyForProduct`` 得到 ``detail_prettify_uri``；
    最小可用方案可直接塞这种 HTML。
    """
    parts = [
        f'<img src="{u}" style="max-width:100%;"/>' for u in image_urls if u
    ]
    return "<p>" + "".join(parts) + "</p>"


def build_publish_model(
    *,
    goods_category: dict[str, Any],
    title: str,
    pic_urls: list[str],
    price: str | float | int,
    stock: int,
    freight_id: int | str,
    market_price: str | float | int | None = None,
    main_image_three_to_four_urls: list[str] | None = None,
    white_background_pic_urls: list[str] | None = None,
    description: str | None = None,
    description_image_urls: list[str] | None = None,
    detail_prettify_uri: str | None = None,
    category_properties: dict[str, Any] | None = None,
    spec_detail: list[dict[str, Any]] | None = None,
    sku_detail: list[dict[str, Any]] | None = None,
    short_product_name: str | None = None,
    delivery_delay_day: str | int = "2",
    reduce_type: str | int = "2",
    pickup_method: str = "0",
    start_sale_type: str | int = "0",
    include_market_price: bool = False,
    support_c_preview: bool = True,
    interest_free_activity_id: str | None = None,
    wrap_values: bool = True,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """组装 ``addWithSchema`` / ``editWithSchema`` 的 ``schema.model``。

    抓包要点（2026-11 add/editWithSchema）
    ------------------------------------
    - 每个字段外层是 ``{ "value": ... }``（可用 ``wrap_values=True`` 自动包）
    - ``freight_id`` / ``delivery_delay_day`` 等常为**字符串**
    - ``sku_detail[].price`` 为元字符串；新建用 ``stock_info.stock_num``
    - ``description`` 为 HTML；另可有 ``detail_prettify_uri``
    - ``start_sale_type``：新建抓包为 ``\"0\"``，编辑曾见 ``\"1\"``
    - ``category_properties`` / 规格 ID 因类目而异，宜从 getSchema 或同类目模板抄

    2026-12 影刀成功包对齐（本色刀纸 / 待产用品 1000005946）
    --------------------------------------------------
    影刀那次能过审的 ``model`` 比我们早期实现多出 8 个「端上默认值」字段，
    它们不是业务参数，而是发布页 JS 初始化表单时会给每个组件写死的默认值；
    后端校验/审核流程按 ``gray_components`` 走全量校验，缺字段会被当成
    “未初始化表单”按另一套更严的规则判「数据异常」。逐项对照：

    - ``ai_spec_assistant``        ``{task_results: null}``  规格 AI 助手占位
    - ``field_appeals``            运费/标题申诉结构（未申诉 = false）
    - ``interest_free_activity``   ``[]``（免息活动列表）
    - ``interest_free_open``       ``false``
    - ``published_warning_alerts`` ``{}``（预警提示）
    - ``qualification``            ``{}``（资质，本类目不需要）
    - ``support_c_preview``        ``true``（详情预览开关）
    - ``reduce_type``              ``\"2\"``（影刀包是 2，我们旧默认 1）

    另外影刀**没有**提交 ``market_price``：市场价由平台按类目规则推导，
    手填反而会进「价格违规」校验；因此改成 ``include_market_price=False``
    默认不发，需要时由调用方显式打开。

    ``reduce_type`` / ``delivery_delay_day`` 的正确取值优先来自 getSchema 的
    ``model.*.value`` 默认值（见 ``schema_default_values``），硬编码默认值
    只是兜底。

    ``wrap_values=False`` 时返回扁平 dict，便于单测或二次加工。
    """
    mp = market_price if market_price is not None else price
    desc = description
    if desc is None and description_image_urls:
        desc = build_description_html(description_image_urls)

    sku = sku_detail if sku_detail is not None else build_sku_detail(
        price=price, stock=stock, for_create=True
    )

    flat: dict[str, Any] = {
        "goods_category": goods_category,
        "title": title,
        "pic": build_pic_value(pic_urls),
        "sku_detail": sku,
        "freight_id": str(freight_id),
        "delivery_delay_day": str(delivery_delay_day),
        "reduce_type": str(reduce_type),
        "pickup_method": str(pickup_method),
        "start_sale_type": str(start_sale_type),
        "presell_type": "0",
        "product_type": "0",
        # ↓ 以下 7 项（加上 reduce_type 共 8 项）是影刀成功包里存在、我们早期
        #   实现完全没有的“表单默认值”。它们不改业务语义，但决定后端走
        #   “全量组件校验”还是“精简校验”，缺失正是「审核不通过 / 数据异常」
        #   的高概率来源。
        "ai_spec_assistant": {"task_results": None},
        "field_appeals": {
            "freight_appeal": {"appealed": False},
            # block_reason 为空串（不是 None）：前端初始值就是 ""。
            "title_appeal": {"appealed": False, "block_reason": ""},
        },
        "interest_free_activity": [],
        "interest_free_open": False,
        "published_warning_alerts": {},
        "qualification": {},
        "support_c_preview": bool(support_c_preview),
    }
    # 市场价默认不发（对齐影刀）：平台按类目规则推导，手填易进「价格违规」校验。
    if include_market_price:
        flat["market_price"] = str(mp)
    # 免息活动模板 ID 来自 getSchema 默认值；没有就别发空对象，避免后端报模板不存在。
    if interest_free_activity_id:
        flat["interest_free_activity_id"] = {
            "activity_template_id": str(interest_free_activity_id)
        }
    if short_product_name is not None:
        flat["short_product_name"] = short_product_name
    if main_image_three_to_four_urls:
        flat["main_image_three_to_four"] = build_pic_value(
            main_image_three_to_four_urls
        )
    if white_background_pic_urls:
        flat["white_background_pic"] = build_pic_value(white_background_pic_urls)
    if desc is not None:
        flat["description"] = desc
    if detail_prettify_uri:
        flat["detail_prettify_uri"] = detail_prettify_uri
    if category_properties is not None:
        flat["category_properties"] = category_properties
    if spec_detail is not None:
        flat["spec_detail"] = spec_detail
    if extra:
        flat.update(extra)
    return wrap_schema_model(flat) if wrap_values else flat


class ProductPublisher:
    """商品发布步骤封装；依赖已 ``load_session`` + 影刀 ``set_risk_params``。"""

    def __init__(self, client: DoudianClient) -> None:
        self.client = client
        self.publish_id: str | None = None

    def ensure_publish_id(self, shop_id: str | int | None = None) -> str:
        """会话级 publish_id；未设置则按店铺 ID 生成。"""
        if self.publish_id:
            return self.publish_id
        sid = shop_id or shop_id_from_client(self.client)
        if not sid:
            raise ValueError("无法生成 publish_id：缺少 shop_id / ecom_gray_shop_id")
        self.publish_id = make_publish_id(sid)
        return self.publish_id

    @staticmethod
    def _parse_body(resp: Any) -> dict[str, Any]:
        if not getattr(resp, "content", None):
            raise ProductApiError(
                "响应体为空（常见原因：缺少影刀注入的 msToken/a_bogus）",
                body={},
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProductApiError(
                f"响应非 JSON: {(resp.text or '')[:200]}",
                body={},
            ) from exc
        if not isinstance(data, dict):
            raise ProductApiError("响应 JSON 不是对象", body={"_raw": data})
        return data

    @classmethod
    def _ensure_ok(cls, resp: Any, *, path: str) -> dict[str, Any]:
        body = cls._parse_body(resp)
        code = body.get("code", body.get("st"))
        if code is not None and str(code) not in {"0", "0.0"}:
            msg = body.get("msg")
            # 接口提示验证码：先阻塞等人在浏览器完成；本请求已失败，仍抛错由上层重跑
            from .human_gate import looks_like_captcha_text, maybe_wait_on_error_text

            if looks_like_captcha_text(msg, code, path):
                maybe_wait_on_error_text(msg, code, path, stage=f"api:{path}")
            raise ProductApiError(
                f"{path} 失败: code={code} msg={msg}",
                code=code,
                body=body,
                path=path,
            )
        return body

    def _common_body_fields(self) -> dict[str, Any]:
        """POST body 里再带一份公共字段（submitPredictTask / getSchema 抓包如此）。

        为什么 appid 要转成 int
        ----------------------
        query 里的 ``appid=1`` 天然是字符串（URL 只有文本）；但 **body** 里前端
        发的是 JSON 数字：抓包 ``{"appid": 1, "__token": "...", "_bid": "...",
        "_lid": "..."}`` —— 只有 ``appid`` 是数字，其余仍是字符串。

        ``client.build_common_params()`` 返回的 appid 已被 ``str()`` 成 ``"1"``
        （供 query 用）。若原样塞进 body，就等于把「字符串 1」交给后端 schema
        校验，属于和前端不一致的隐形差异。这里只对纯数字做一次还原。
        """
        params = self.client.build_common_params()
        appid: Any = params.get("appid")
        if isinstance(appid, str) and appid.isdigit():
            appid = int(appid)
        return {
            "appid": appid,
            "__token": params.get("__token"),
            "_bid": params.get("_bid"),
            "_lid": params.get("_lid"),
        }

    def get_category_detail(self, category_leaf_ids: str | int | list[int | str]) -> dict[str, Any]:
        """``GET /product/tproduct/getCategoryDetail``（无需 a_bogus）。"""
        if isinstance(category_leaf_ids, (list, tuple)):
            ids = ",".join(str(x) for x in category_leaf_ids)
        else:
            ids = str(category_leaf_ids)
        path = "/product/tproduct/getCategoryDetail"
        resp = self.client.get(path, params={"category_leaf_ids": ids})
        return self._ensure_ok(resp, path=path)

    def can_create_good(self) -> dict[str, Any]:
        """``GET /product/tproduct/canCreateGood``（无需 a_bogus；探活可用）。"""
        path = "/product/tproduct/canCreateGood"
        resp = self.client.get(path)
        return self._ensure_ok(resp, path=path)

    def list_products(
        self,
        *,
        page: int = 1,
        page_size: int = 10,
        **extra_params: Any,
    ) -> dict[str, Any]:
        """``GET /product/tproduct/list``（无需 a_bogus）。

        列表项含 ``product_id`` / 类目 / 价格，但**不含** ``freight_id``；
        运费需再调 ``preview_detail``。
        """
        path = "/product/tproduct/list"
        params = {"page": page, "pageSize": page_size, **extra_params}
        resp = self.client.get(path, params=params)
        return self._ensure_ok(resp, path=path)

    def preview_detail(self, product_id: str | int) -> dict[str, Any]:
        """``GET /product/tproduct/previewDetail``（无需 a_bogus）。

        实探：返回里有 ``freight_id`` / ``freight_name`` / ``pic`` /
        ``spec_prices``（价格单位为**分**）/ ``product_format`` 等，
        可当「从已有商品抄运费模板」的数据源。
        """
        path = "/product/tproduct/previewDetail"
        resp = self.client.get(path, params={"product_id": str(product_id)})
        return self._ensure_ok(resp, path=path)

    def get_freight_template_list(self, **extra_params: Any) -> dict[str, Any]:
        """``GET /freight/template/getFreightTemplateList``（店内运费模板）。

        抓包对齐（ffa/g/list，2026-11）
        ------------------------------
        - query：``_a=1`` + 公共 ``appid/__token/_bid/_lid`` + 可选 msToken/a_bogus
        - 成功 ``data.list[]``：``id`` / ``template_name`` / ``shop_id`` …
        - ``id=0`` 且名为「包邮」是占位，提交时不要用
        """
        path = "/freight/template/getFreightTemplateList"
        params = {"_a": "1", **extra_params}
        resp = self.client.get(path, params=params)
        return self._ensure_ok(resp, path=path)

    def resolve_freight_id(
        self,
        freight_id: int | str | None = None,
        *,
        from_product_id: str | int | None = None,
    ) -> int:
        """解析运费模板 ID。

        优先级：显式 ``freight_id`` > 指定商品 ``previewDetail`` >
        店铺商品列表第一条的 ``previewDetail``。

        按名称匹配请优先 ``get_freight_template_list``（见流水线）；
        本方法仅作无名称时的数值回退。
        """
        if freight_id is not None:
            return int(freight_id)
        pid = from_product_id
        if pid is None:
            listed = self.list_products(page=1, page_size=1)
            rows = listed.get("data") or []
            if not rows:
                raise ProductApiError(
                    "店铺暂无商品，无法从 previewDetail 回退 freight_id；请显式传入",
                    body=listed,
                    path="/product/tproduct/list",
                )
            pid = rows[0].get("product_id")
        detail = self.preview_detail(pid)
        data = detail.get("data") or {}
        fid = data.get("freight_id")
        if fid is None:
            raise ProductApiError(
                f"previewDetail 无 freight_id: product_id={pid}",
                body=detail,
                path="/product/tproduct/previewDetail",
            )
        return int(fid)

    def submit_predict_task(
        self,
        *,
        files: list[dict[str, str]],
        publish_id: str | None = None,
        shop_id: str | int | None = None,
        scene: int = 5,
    ) -> dict[str, Any]:
        """主图/素材预测（需影刀风控参数）。"""
        if not files:
            raise ValueError("files 不能为空")
        pid = publish_id or self.ensure_publish_id(shop_id)
        self.publish_id = pid

        path = "/product/tproduct/submitPredictTask"
        payload = {
            "publish_id": pid,
            "scene": scene,
            "files": files,
            **self._common_body_fields(),
        }
        resp = self.client.post(path, json=payload)
        body = self._ensure_ok(resp, path=path)
        data = body.get("data")
        if isinstance(data, dict):
            data.setdefault("publish_id", pid)
        elif data is None:
            body["data"] = {"publish_id": pid}
        return body

    # getSchema 里 title/pic 等 async_check 用的空 context_str 模板（对齐抓包）
    _BADWORD_CONTEXT_STR = (
        '{"product_id":"","category_id":"","shop_id":"","version":"",'
        '"biz_identity":"xiaodian","ability":[],"model_type":"",'
        '"operation_type":"","operation_list":null,"gray_components":null,'
        '"feature":null,"token":"","n_token":"","fast_publish_type":"",'
        '"business_code":"","capability_codes":null,"identity_extension":""}'
    )

    # schema field id → getBadWordHint body.key
    _BADWORD_FIELD_KEYS = {
        "title": "name",
        "pic": "pics",
        "main_image_three_to_four": "main_image_three_to_four",
        "white_background_pic": "white_background_pic",
        "description": "description",
    }

    def get_bad_word_hint(
        self,
        field: str,
        *,
        category_leaf_id: int | str | None = None,
        title: str | None = None,
        value: str = "",
        values: list[Any] | None = None,
        key: str | None = None,
        product_type: int | str = 0,
        extra: Any = None,
        context_str: str | None = None,
    ) -> dict[str, Any]:
        """标题/图片敏感词检测：``POST /product/tproduct/getBadWordHint``。

        对齐发布页 schema ``async_check``（人手失焦/改图会触发）：
        - 标题：``_field=title``，body ``key=name`` + ``title`` / ``value``
        - 主图：``_field=pic``，body ``key=pics`` + ``values=[{url},…]``
        - 主图3:4 / 白底图：``_field`` 与 ``key`` 同字段名
        """
        field_id = str(field or "").strip()
        if not field_id:
            raise ValueError("field 不能为空")
        body_key = key or self._BADWORD_FIELD_KEYS.get(field_id, field_id)
        payload: dict[str, Any] = {
            "key": body_key,
            "product_type": product_type,
            "value": value if value is not None else "",
            "context_str": context_str or self._BADWORD_CONTEXT_STR,
            **self._common_body_fields(),
        }
        if category_leaf_id is not None and str(category_leaf_id).strip():
            payload["category_leaf_id"] = str(category_leaf_id)
        if field_id == "title" or title is not None:
            # 标题检测：title 与 value 通常同为完整标题（prefix+正文+suffix）
            full = str(title if title is not None else value or "")
            payload["title"] = full
            if not payload.get("value"):
                payload["value"] = full
        if values is not None:
            payload["values"] = values
        if extra is not None:
            payload["extra"] = extra

        path = "/product/tproduct/getBadWordHint"
        # query ``_field`` 对齐前端（监控里可见 title / white_background_pic 等）
        resp = self.client.post(path, params={"_field": field_id}, json=payload)
        return self._ensure_ok(resp, path=path)

    def predict_category_n(
        self,
        *,
        title: str,
        pic_urls: list[str] | None = None,
        publish_id: str | None = None,
        scene: str = "predict_by_title_and_img",
        async_task_id: str | None = None,
        is_auction_or_mass: bool = False,
        extra: dict[str, Any] | None = None,
        post_json: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """AI 推荐类目单次请求：``POST /product/tproduct/predictCategoryN``。

        抓包对齐（2026-11-26 发布页）
        ------------------------------
        body::

            {
              "scene": "predict_by_title_and_img",
              "title": "...",
              "pic": [{"url": "https://..."}],
              "publish_id": "{shop_id}{ms}",
              "is_auction_or_mass": false,
              "async_task_id": "<轮询时带上>",  // 首次可省略
              "appid" / "__token" / "_bid" / "_lid": 公共字段
            }

        首次常返回 ``async_task_status=running``；需带同一 ``async_task_id``
        按 ``interval``（毫秒）轮询，直到 ``success`` 且
        ``candidate_category_details`` 有结果。完整轮询见
        ``predict_category_n_until_done``。
        """
        name = str(title or "").strip()
        if not name:
            raise ValueError("title 不能为空")
        urls = [str(u).strip() for u in (pic_urls or []) if str(u).strip()]
        if not urls:
            raise ValueError("pic_urls 不能为空")
        pid = publish_id or self.ensure_publish_id()
        self.publish_id = pid
        payload: dict[str, Any] = {
            "scene": scene,
            "title": name,
            "pic": [{"url": u} for u in urls],
            "publish_id": str(pid),
            "is_auction_or_mass": bool(is_auction_or_mass),
            **self._common_body_fields(),
        }
        # 轮询时必须带回；首次不要传空串（开放平台/抓包均忌空 async_task_id）
        if async_task_id and str(async_task_id).strip():
            payload["async_task_id"] = str(async_task_id).strip()
        if extra:
            payload.update(extra)
        path = "/product/tproduct/predictCategoryN"
        # 首次预测和后续轮询使用同一发布页会话，离线调用方沿用原 HTTP 客户端。
        if post_json is not None:
            return post_json(path, payload)
        resp = self.client.post(path, json=payload)
        return self._ensure_ok(resp, path=path)

    def predict_category_n_until_done(
        self,
        *,
        title: str,
        pic_urls: list[str] | None = None,
        publish_id: str | None = None,
        scene: str = "predict_by_title_and_img",
        is_auction_or_mass: bool = False,
        poll: bool = True,
        default_interval_ms: int = 1000,
        default_timeout_ms: int = 32000,
        extra: dict[str, Any] | None = None,
        post_json: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """AI 推荐类目：首次请求 + 按需轮询至 ``success`` / 超时。

        :return: 最后一次成功业务响应（含 ``candidate_category_details`` 时最有用）
        :raises ProductApiError: 业务失败或轮询超时仍无结果
        """
        started = time.time()
        deadline = started + max(1.0, default_timeout_ms / 1000.0)
        body = self.predict_category_n(
            title=title,
            pic_urls=pic_urls,
            publish_id=publish_id,
            scene=scene,
            is_auction_or_mass=is_auction_or_mass,
            extra=extra,
            post_json=post_json,
        )
        if not poll:
            return body

        task_id = ""
        interval_ms = default_interval_ms
        while True:
            data = body.get("data") if isinstance(body, dict) else None
            data = data if isinstance(data, dict) else {}
            status = str(data.get("async_task_status") or "").strip().lower()
            task_id = str(data.get("async_task_id") or task_id or "").strip()
            # 已有候选类目或明确 success → 结束
            cands = data.get("candidate_category_details")
            if status in {"success", "succeeded", "done"} or (
                not status and isinstance(cands, list) and cands
            ):
                return body
            if status in {"failed", "fail", "error"}:
                raise ProductApiError(
                    f"predictCategoryN 异步失败: status={status}",
                    body=body,
                    path="/product/tproduct/predictCategoryN",
                )
            # 响应可下发 interval / timeout（毫秒）
            try:
                interval_ms = int(data.get("interval") or interval_ms)
            except (TypeError, ValueError):
                pass
            try:
                tout = data.get("timeout")
                if tout is not None:
                    deadline = started + max(1.0, float(tout) / 1000.0)
            except (TypeError, ValueError):
                pass
            if time.time() >= deadline:
                raise ProductApiError(
                    "predictCategoryN 轮询超时仍无候选类目",
                    body=body,
                    path="/product/tproduct/predictCategoryN",
                )
            if not task_id:
                # running 却无 task_id：无法轮询，直接返回当次结果
                return body
            time.sleep(max(0.2, interval_ms / 1000.0))
            body = self.predict_category_n(
                title=title,
                pic_urls=pic_urls,
                publish_id=publish_id or self.publish_id,
                scene=scene,
                async_task_id=task_id,
                is_auction_or_mass=is_auction_or_mass,
                extra=extra,
                post_json=post_json,
            )

    def get_schema(
        self,
        *,
        category_leaf_id: int | str | None = None,
        model: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        publish_id: str | None = None,
        title: str | None = None,
        pic_urls: list[str] | None = None,
        operation_type: str = "select_normal,normal",
        category_appeal: bool = False,
        **extra: Any,
    ) -> dict[str, Any]:
        """拉取发布 schema（**需 msToken/a_bogus**）。

        抓包对齐（切类目/图文智能发布后）
        --------------------------------
        body::

            {
              "context": {
                "feature": {
                  "session_publish_id": "...",
                  "is_publish_by_pic": "false",
                  "image_smart_publish_info": "[\\"https://...\\"]"  // 可选
                },
                "operation_type": "select_normal,normal",
                "category_id": "1000005946",
                "ability": []
              },
              "model": {
                "pic": {"value": [{"url": "..."}]},
                "title": {"value": "..."},
                "goods_category_appeal": {"value": false}
              },
              "appid" / "__token" / "_bid" / "_lid"
            }

        成功 ``data`` 含：
        - ``context.token`` / ``n_token``（提交 addWithSchema 要用）
        - ``model.category_properties.items``（属性定义 + options + required）
        - 各字段默认 ``value``（如 after_sale、delivery_delay_day）

        响应头可能带 ``x-ms-token``：本方法会写回 client 的 msToken。
        """
        path = "/product/tproduct/getSchema"
        pid = publish_id or self.ensure_publish_id()
        ctx: dict[str, Any] = dict(context or {})
        feature = ctx.setdefault("feature", {})
        if not isinstance(feature, dict):
            feature = {}
            ctx["feature"] = feature
        feature.setdefault("session_publish_id", pid)
        # 类目申诉抓包来自图片发布入口，普通发布保持原默认值。
        if category_appeal:
            feature.update(is_publish_by_pic="true", publish_by_pic="true",
                           is_in_category_page="true", pub_by_pic_entry_scene="2")
        feature.setdefault("is_publish_by_pic", "false")
        if pic_urls and "image_smart_publish_info" not in feature:
            feature["image_smart_publish_info"] = json.dumps(
                list(pic_urls), ensure_ascii=False, separators=(",", ":")
            )
        ctx.setdefault("operation_type", operation_type)
        ctx.setdefault("ability", [])
        if category_leaf_id is not None:
            ctx["category_id"] = str(category_leaf_id)

        # model：请求里也是 {field:{value}}；允许传扁平再包装
        mdl: dict[str, Any] = dict(model or {})
        if title is not None and "title" not in mdl:
            mdl["title"] = wrap_schema_field(title)
        if pic_urls is not None and "pic" not in mdl:
            mdl["pic"] = wrap_schema_field(build_pic_value(pic_urls))
        mdl.setdefault("goods_category_appeal", wrap_schema_field(category_appeal))

        payload: dict[str, Any] = {
            "context": ctx,
            "model": mdl,
        }
        payload.update(extra)
        payload.update(self._common_body_fields())
        resp = self.client.post(path, json=payload)
        # 刷新 msToken（抓包响应头 x-ms-token）
        new_ms = resp.headers.get("x-ms-token") or resp.headers.get("X-Ms-Token")
        if new_ms:
            self.client.set_risk_params(ms_token=new_ms)
        return self._ensure_ok(resp, path=path)

    def refetch_schema(
        self,
        *,
        action: str,
        context: dict[str, Any],
        model: dict[str, Any],
        trigger: Any = None,
        trigger_type: str = "",
        **extra: Any,
    ) -> dict[str, Any]:
        """``POST /product/tproduct/refetchSchema?action=``（同步回填，需风控）。

        与 ``asyncRefetchSchema`` 同形 body，但路径不同、当次直接返回
        ``data.model`` 增量（无 ``async_options`` 轮询）。

        抓包对齐（运费下拉 ``freight_template_options_load``）
        ----------------------------------------------------
        - 响应 ``data.model.freight_id.options``：``[{label, value}, ...]``
        - 常带预填 ``data.model.freight_id.value``
        """
        act = str(action or "").strip()
        if not act:
            raise ValueError("action 不能为空")
        path = "/product/tproduct/refetchSchema"
        payload: dict[str, Any] = {
            "trigger": [] if trigger is None else trigger,
            "trigger_type": trigger_type,
            "context": context,
            "model": model,
        }
        payload.update(extra)
        payload.update(self._common_body_fields())
        resp = self.client.post(path, json=payload, params={"action": act})
        new_ms = resp.headers.get("x-ms-token") or resp.headers.get("X-Ms-Token")
        if new_ms:
            self.client.set_risk_params(ms_token=new_ms)
        return self._ensure_ok(resp, path=path)

    def async_refetch_schema(
        self,
        *,
        action: str,
        context: dict[str, Any],
        model: dict[str, Any],
        trigger: Any = None,
        trigger_type: str = "manual",
        **extra: Any,
    ) -> dict[str, Any]:
        """``POST /product/tproduct/asyncRefetchSchema?action=``（需风控）。

        抓包对齐（尺码图 AI ``size_info_template_id_upload_refresh``）
        ----------------------------------------------------------
        - query：``action`` + 公共 ``appid/__token/_bid/...`` + msToken/a_bogus
        - body：``trigger`` / ``trigger_type`` / ``context`` / ``model`` + 公共字段
        - ``context.feature.size_info_template_img`` = 尺码图 CDN
        - 成功 ``data.async_options``：``{url, interval, timeout}``，再轮询
          ``getAsyncRefetchSchema``
        """
        act = str(action or "").strip()
        if not act:
            raise ValueError("action 不能为空")
        path = "/product/tproduct/asyncRefetchSchema"
        payload: dict[str, Any] = {
            "trigger": [] if trigger is None else trigger,
            "trigger_type": trigger_type,
            "context": context,
            "model": model,
        }
        payload.update(extra)
        payload.update(self._common_body_fields())
        resp = self.client.post(path, json=payload, params={"action": act})
        new_ms = resp.headers.get("x-ms-token") or resp.headers.get("X-Ms-Token")
        if new_ms:
            self.client.set_risk_params(ms_token=new_ms)
        return self._ensure_ok(resp, path=path)

    def get_async_refetch_schema(
        self,
        *,
        action: str,
        task_id: str,
        context: dict[str, Any] | None = None,
        model: dict[str, Any] | None = None,
        trigger: Any = None,
        trigger_type: str = "manual",
        **extra: Any,
    ) -> dict[str, Any]:
        """轮询 ``POST /product/tproduct/getAsyncRefetchSchema?action=&task_id=``。

        前端 ``async_options.url`` 只带 query；实际仍走 schema refetch（带
        context/model 快照）。成功时 ``data.status=success`` 且 ``data.model``
        含待回填字段。
        """
        act = str(action or "").strip()
        tid = str(task_id or "").strip()
        if not act or not tid:
            raise ValueError("action / task_id 不能为空")
        path = "/product/tproduct/getAsyncRefetchSchema"
        payload: dict[str, Any] = {
            "trigger": [] if trigger is None else trigger,
            "trigger_type": trigger_type,
            "context": context if context is not None else {},
            "model": model if model is not None else {},
        }
        payload.update(extra)
        payload.update(self._common_body_fields())
        resp = self.client.post(
            path,
            json=payload,
            params={"action": act, "task_id": tid},
        )
        new_ms = resp.headers.get("x-ms-token") or resp.headers.get("X-Ms-Token")
        if new_ms:
            self.client.set_risk_params(ms_token=new_ms)
        return self._ensure_ok(resp, path=path)

    def poll_async_refetch_until_done(
        self,
        start_body: dict[str, Any],
        *,
        context: dict[str, Any],
        model: dict[str, Any],
        default_interval_ms: int = 2000,
        default_timeout_ms: int = 40000,
        trigger: Any = None,
        trigger_type: str = "manual",
    ) -> dict[str, Any]:
        """消费 ``async_options``：按 interval 轮询至 success / 失败 / 超时。

        若首次响应没有 ``async_options``（同步完成），直接返回 ``start_body``。
        """
        # 延迟导入：避免 product ↔ size_ai 循环依赖（解析 URL / sleep）
        from .size_ai import parse_async_options_url, sleep_ms

        data = start_body.get("data") if isinstance(start_body, dict) else None
        data = data if isinstance(data, dict) else {}
        opts = data.get("async_options") if isinstance(data.get("async_options"), dict) else {}
        url = str(opts.get("url") or "").strip()
        if not url:
            # 同步回填：可能已有 model
            return start_body

        parsed = parse_async_options_url(url)
        action = str(parsed.get("action") or "").strip()
        task_id = str(parsed.get("task_id") or "").strip()
        if not action or not task_id:
            raise ProductApiError(
                f"async_options.url 缺少 action/task_id: {url}",
                body=start_body,
                path="/product/tproduct/asyncRefetchSchema",
            )

        started = time.time()
        try:
            interval_ms = int(opts.get("interval") or default_interval_ms)
        except (TypeError, ValueError):
            interval_ms = default_interval_ms
        try:
            timeout_ms = int(opts.get("timeout") or default_timeout_ms)
        except (TypeError, ValueError):
            timeout_ms = default_timeout_ms
        deadline = started + max(1.0, timeout_ms / 1000.0)

        body = start_body
        while True:
            if time.time() >= deadline:
                raise ProductApiError(
                    f"getAsyncRefetchSchema 轮询超时 action={action} task_id={task_id}",
                    body=body,
                    path="/product/tproduct/getAsyncRefetchSchema",
                )
            sleep_ms(interval_ms)
            body = self.get_async_refetch_schema(
                action=action,
                task_id=task_id,
                context=context,
                model=model,
                trigger=trigger,
                trigger_type=trigger_type,
            )
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            status = str(data.get("status") or "").strip().lower()
            if status in {"success", "succeeded", "done"}:
                return body
            if status in {"failed", "fail", "error", "terminated"}:
                raise ProductApiError(
                    f"getAsyncRefetchSchema 异步失败: status={status}",
                    body=body,
                    path="/product/tproduct/getAsyncRefetchSchema",
                )
            # 仍在跑：可能再次下发 async_options
            more = data.get("async_options") if isinstance(data.get("async_options"), dict) else {}
            if more.get("url"):
                parsed2 = parse_async_options_url(str(more.get("url")))
                action = str(parsed2.get("action") or action).strip()
                task_id = str(parsed2.get("task_id") or task_id).strip()
                try:
                    interval_ms = int(more.get("interval") or interval_ms)
                except (TypeError, ValueError):
                    pass
                try:
                    if more.get("timeout") is not None:
                        deadline = started + max(
                            1.0, float(more.get("timeout")) / 1000.0
                        )
                except (TypeError, ValueError):
                    pass
                continue
            # 无 status 但已有 model 尺码字段 → 视为完成
            mdl = data.get("model") if isinstance(data.get("model"), dict) else {}
            if any(
                k in mdl
                for k in ("size_info_template_id", "size_info", "size_chart_form")
            ):
                return body

    def _build_schema_submit_payload(
        self,
        *,
        model: dict[str, Any] | None = None,
        schema: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        category_id: int | str | None = None,
        product_id: str | int | None = None,
        check_status: int | str = 2,
        request_extra: dict[str, Any] | None = None,
        pass_through_extra: dict[str, Any] | None = None,
        session: dict[str, Any] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """拼 add/editWithSchema 公共 body（对齐 2026-11 编辑抓包）。

        顶层字段：``schema`` / ``context`` / ``category_id`` / ``check_status`` /
        ``request_extra`` / ``pass_through_extra`` / ``session`` + 公共
        ``appid/__token/_bid/_lid``；编辑时多 ``product_id``。
        """
        if schema is None:
            if model is None:
                raise ValueError("必须提供 schema 或 model")
            # model 可能已是 {field:{value}}；context 通常来自 getSchema
            schema = {"model": model}
            if context is not None:
                schema["context"] = context
        elif context is not None and "context" not in schema:
            schema = {**schema, "context": context}

        # 类目：顶层 category_id 与 schema.context.category_id 常同时出现
        ctx = (schema.get("context") if isinstance(schema, dict) else None) or {}
        cid = category_id or (ctx.get("category_id") if isinstance(ctx, dict) else None)
        if cid is None and isinstance(schema.get("model"), dict):
            gc = schema["model"].get("goods_category")
            inner = gc.get("value") if isinstance(gc, dict) else None
            if isinstance(inner, dict) and inner.get("category_leaf_id") is not None:
                cid = inner["category_leaf_id"]

        payload: dict[str, Any] = {
            "schema": schema,
            "check_status": int(check_status),
            "pass_through_extra": pass_through_extra if pass_through_extra is not None else {},
            "request_extra": request_extra if request_extra is not None else {},
            "session": session if session is not None else {},
        }
        if cid is not None:
            payload["category_id"] = str(cid)
        # 顶层再带一份 context：影刀抓包里它永远是**精简版**（不含
        # gray_components），全量只放在 schema.context。这里统一裁剪，
        # 避免调用方直接把 getSchema 的全量 context 传进来导致 body 膨胀。
        full_ctx = None
        if isinstance(context, dict):
            full_ctx = context
        elif isinstance(schema, dict) and isinstance(schema.get("context"), dict):
            full_ctx = schema["context"]
        if isinstance(full_ctx, dict) and full_ctx:
            payload["context"] = {
                k: full_ctx[k] for k in TOP_LEVEL_CONTEXT_KEYS if k in full_ctx
            }
        if product_id is not None:
            payload["product_id"] = str(product_id)
        payload.update(extra)
        payload.update(self._common_body_fields())
        return payload

    def add_with_schema(
        self,
        *,
        schema: dict[str, Any] | None = None,
        model: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        category_id: int | str | None = None,
        check_status: int | str = 2,
        request_extra: dict[str, Any] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """新建商品：``POST /product/tproduct/addWithSchema?check_status=``。

        body 与 ``editWithSchema`` 同形，但**没有** ``product_id``。
        ``check_status=2`` 对齐实抓（提审/上架相关）。
        """
        path = "/product/tproduct/addWithSchema"
        payload = self._build_schema_submit_payload(
            model=model,
            schema=schema,
            context=context,
            category_id=category_id,
            check_status=check_status,
            request_extra=request_extra,
            **extra,
        )
        resp = self.client.post(
            path,
            params={"check_status": str(check_status)},
            json=payload,
        )
        return self._ensure_ok(resp, path=path)

    def edit_with_schema(
        self,
        *,
        product_id: str | int,
        schema: dict[str, Any] | None = None,
        model: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        category_id: int | str | None = None,
        check_status: int | str = 2,
        request_extra: dict[str, Any] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        """编辑已有商品：``POST /product/tproduct/editWithSchema?check_status=``。

        抓包成功响应：``data.audit_pass == true``。
        ``context.token`` / ``n_token`` / ``session_publish_id`` 一般来自页面
        打开时的 getSchema，影刀联调时应整包带回。
        """
        path = "/product/tproduct/editWithSchema"
        payload = self._build_schema_submit_payload(
            model=model,
            schema=schema,
            context=context,
            category_id=category_id,
            product_id=product_id,
            check_status=check_status,
            request_extra=request_extra,
            **extra,
        )
        resp = self.client.post(
            path,
            params={"check_status": str(check_status)},
            json=payload,
        )
        return self._ensure_ok(resp, path=path)

    # 发布页 batchupload 单次上限（超出会业务失败）；默认改为每次 1 张
    BATCH_UPLOAD_MAX = 10
    # 防风控默认：一张一张传（可用 batch_size 显式改回批量）
    BATCH_UPLOAD_DEFAULT_SIZE = 1

    @staticmethod
    def _upload_interval_bounds() -> tuple[float, float]:
        """张间间隔秒数上下限（环境变量可覆盖，默认 3–6）。"""

        def _f(name: str, default: float) -> float:
            raw = (os.getenv(name) or "").strip()
            if not raw:
                return default
            try:
                return float(raw)
            except ValueError:
                return default

        # 默认 3–6s：配合传图后 40–60s，单次上架墙钟约 3 分钟。
        lo = max(0.0, _f("DOUDIAN_UPLOAD_INTERVAL_MIN_SEC", 3.0))
        hi = max(0.0, _f("DOUDIAN_UPLOAD_INTERVAL_MAX_SEC", 6.0))
        if hi < lo:
            lo, hi = hi, lo
        return lo, hi

    def _sleep_between_uploads(self, *, index: int, total: int) -> None:
        """每张上传成功后、下一张之前随机等待（最后一张不再等）。"""
        if index >= total - 1:
            return
        lo, hi = self._upload_interval_bounds()
        if hi <= 0 and lo <= 0:
            return
        sec = random.uniform(lo, hi) if hi > lo else lo
        # 讲解：连发多图易加重「非人手」特征；张间停顿对齐手动选图节奏
        time.sleep(sec)

    def batch_upload_images(
        self,
        file_paths: list[str | Path] | str | Path,
        *,
        request_source: str = "pc",
        extra: dict[str, Any] | None = None,
        batch_size: int | None = None,
        on_uploaded: Callable[[list[str]], None] | None = None,
    ) -> dict[str, Any]:
        """发布页上传图片（默认**一张一张**，张间随机间隔）。

        抓包对齐
        --------
        - ``POST /product/img/batchupload``，``_bid=ffa_goods``
        - multipart：``image[0]`` / ``image[1]`` …（binary）
        - 另有表单字段 ``extra`` = ``{"request_source":"pc"}``
        - 成功响应：``data: ["https://p3-aio.ecombdimg.com/obj/..."]``（字符串数组）
        - **需要**影刀注入的 ``msToken`` / ``a_bogus``（及可选 CSRF）
        - 默认 ``batch_size=1``：逐张上传，张间 ``DOUDIAN_UPLOAD_INTERVAL_*``（默认 3–6s）
        - 接口硬上限仍为 10；显式传更大 ``batch_size`` 可恢复分批
        - ``on_uploaded``：每批成功后回调本批 CDN URL 列表（用于图检 / 标题检）

        返回值在原 body 上额外塞 ``urls``，方便直接喂给 ``pic`` /
        ``submit_predict_task``。
        """
        if isinstance(file_paths, (str, Path)):
            paths = [Path(file_paths)]
        else:
            paths = [Path(p) for p in file_paths]
        if not paths:
            raise ValueError("file_paths 不能为空")
        for p in paths:
            if not p.is_file():
                raise FileNotFoundError(p)

        size = (
            batch_size
            if batch_size is not None
            else self.BATCH_UPLOAD_DEFAULT_SIZE
        )
        size = max(1, min(int(size), self.BATCH_UPLOAD_MAX))

        # 多张且每批 size 张：循环上传，合并 CDN URL；批间（张间）休眠
        if len(paths) > size:
            all_urls: list[str] = []
            last_body: dict[str, Any] = {}
            chunks = [
                paths[i : i + size] for i in range(0, len(paths), size)
            ]
            for bi, chunk in enumerate(chunks):
                # 内层不再传 on_uploaded，避免单张叶子回调索引错乱；由本层统一触发
                part = self.batch_upload_images(
                    chunk,
                    request_source=request_source,
                    extra=extra,
                    batch_size=size,
                    on_uploaded=None,
                )
                got = list(part.get("urls") or [])
                if len(got) != len(chunk):
                    raise ProductApiError(
                        f"batchupload 分批结果数不匹配 "
                        f"(batch {bi + 1}): want={len(chunk)} got={len(got)}",
                        body=part,
                        path="/product/img/batchupload",
                    )
                all_urls.extend(got)
                last_body = part
                if on_uploaded is not None:
                    on_uploaded(list(got))
                # 批间间隔：默认 size=1 时即「每张上传完等 3–6 秒」
                self._sleep_between_uploads(index=bi, total=len(chunks))
            last_body = dict(last_body)
            last_body["urls"] = all_urls
            last_body["data"] = list(all_urls)
            last_body["batch_count"] = len(chunks)
            return last_body

        # requests 的 files：字段名 image[0]…；第三元为 MIME。
        # 知识点：multipart 里文件字段名必须带下标，对齐前端 FormData。
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        for i, p in enumerate(paths):
            mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            files.append((f"image[{i}]", (p.name, p.read_bytes(), mime)))

        extra_obj = dict(extra or {})
        extra_obj.setdefault("request_source", request_source)
        data = {"extra": json.dumps(extra_obj, ensure_ascii=False, separators=(",", ":"))}

        path = "/product/img/batchupload"
        # 走 client.post：自动拼 Cookie + __token + msToken/a_bogus；
        # 不要传 json=，否则会覆盖 multipart。
        resp = self.client.post(path, data=data, files=files)
        # requests 设 files 时会自带 multipart Content-Type；若默认头带了
        # application/json 可能干扰，client 层未强制 Content-Type 则无妨。
        body = self._ensure_ok(resp, path=path)
        raw = body.get("data")
        urls: list[str] = []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item:
                    urls.append(item)
                elif isinstance(item, dict):
                    # 容错：若将来改成 {url: ...}
                    u = item.get("url") or item.get("uri")
                    if u:
                        urls.append(str(u))
        body["urls"] = urls
        if on_uploaded is not None:
            on_uploaded(list(urls))
        return body

    def upload_image(
        self,
        file_path: str | Path,
        *,
        folder_id: str | None = None,
        source: str = "1",
        need_qualify_protect: bool = False,
    ) -> dict[str, Any]:
        """上传图片到素材中心（备选；发布页请优先 ``batch_upload_images``）。

        对齐前端：``POST /shopuser/material/upload_image?_bid=ffa-material``，
        multipart 字段 ``file`` / ``source`` / 可选 ``folder_id``。

        说明：该接口对风控/权限敏感；失败时请改用影刀上传或 ``batch_upload_images``。
        """
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(path)

        # 素材模块 _bid 与商品不同
        old_bid = self.client.bid
        self.client.bid = "ffa_material"
        try:
            url = "/shopuser/material/upload_image"
            files = {"file": (path.name, path.read_bytes())}
            data: dict[str, str] = {"source": str(source)}
            if folder_id:
                data["folder_id"] = str(folder_id)
            if need_qualify_protect:
                data["need_qualify_protect"] = "true"
            resp = self.client.post(url, data=data, files=files)
            return self._ensure_ok(resp, path=url)
        finally:
            self.client.bid = old_bid
