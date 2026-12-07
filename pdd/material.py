# -*- coding: utf-8 -*-
"""拼多多商品素材信息（只读查询）。

接口
----
``POST mms.pinduoduo.com/giraffe/mms/material/goodsMaterialInfo``

请求体两个字段都必填，缺任一返回 ``3000000 参数校验失败``::

    {"goods_id": 1034684938328, "type": 1}

响应（2026-11-26 实测，去掉 anti-content 也能过）::

    {"success": true, "error_code": 1000000, "error_msg": null,
     "result": {
       "latest_material_id": 56686815968,
       "latest_material": "https://img.pddpic.com/mms-goods-image/2026-11-26/<uuid>.png.a.jpeg",
       "check_status": 0,
       "check_comment": null,
       "online_material": null
     }}

字段语义（实测 + 推断，标「推断」的待更多样本确认）
--------------------------------------------------
=====================  ==========================================================
``latest_material_id``  最新一次提交的素材 ID。换素材后这个值会变。
``latest_material``     最新素材的 CDN 地址（``img.pddpic.com``，注意与上传时拿到的
                        ``pfs.pinduoduo.com`` 不是同一个域：前者是图片 CDN，
                        后者是上传入口）。文件名后缀 ``.png.a.jpeg`` 表示原图是
                        PNG、平台已转码成 JPEG。
``check_status``        素材审核状态。实测 0 = 未出结果/待审（推断）。
``check_comment``       审核意见，未通过时的原因文案；``null`` 表示没有意见。
``online_material``     已上线素材地址；``null`` 表示还没生效到线上（推断）。
=====================  ==========================================================

它在你抓到的链路里的位置
------------------------
referer 是 ``/goods/goods_add/index?...&goods_id=...&type=add``，说明它是**商品
编辑页打开时**调用的：进来先读这个商品「当前用的素材 + 审核状态」，再决定要不要
上传新图。所以它是**只读**的——只查不写，调用多次结果不变（已实测）。

与 ``pdd.galerie`` 的关系
-------------------------
``galerie`` 负责把图存进对象存储并返回 URL；这个接口负责告诉你「某个商品现在挂的
素材是哪张、审没审过」。两者拼起来才是完整的素材流程::

    上传（galerie） → 拿到图片 URL → 提交到商品 → 再查这个接口看审核状态

注意 ``type`` 的语义尚未完全确认：实测同一商品 type=1 有数据，type=0/2/3/4/5 全
返回 null（推断 type 是「素材位」编号，不同位对应不同用途）。有更多商品样本后补。

标准库 / 第三方依赖
------------------
- ``dataclasses``：把返回结构定成不可变值对象，避免调用方按字符串取键。
- 无第三方依赖，HTTP 走 ``pdd.client``。

素材中心（写侧，2026-12-02 收编）
---------------------------------
商品素材页 ``/goods/goods_materials`` 用的是另一族接口：

| 动作 | 接口 | 请求体 |
|------|------|--------|
| 列表 | ``POST /giraffe/mms/material/queryByGoods`` | ``{page,page_size,type_list,order_by,is_onsale,sold_out}`` |
| 上传/更新 | ``POST /giraffe/mms/material/create`` | ``{goods_id,type,content,source:4}`` |
| 删除 | ``POST /giraffe/mms/material/delete`` | ``{id}`` |

前端调用点（``materials.*.chunk.js``）写得很直白::

    m = {content: r, type: h, goods_id: t.goods_id || 0, source: 4}
    materialsUpload(m)          // POST /giraffe/mms/material/create

``source: 4`` 表示「商品素材页人工上传」，必须带；``type`` 是素材位编号
（实测 ``1`` = 白底图，``type_name`` 可从列表响应里读到）。

**这是解 ``1000132 素材中心短标题长度需介于8~20个字`` 的关键**：
submit 读的是素材中心那条记录的短标题，而不是 ``edit`` 请求体里的 ``tiny_name``。
"""

from __future__ import annotations

# dataclass：返回结构做成值对象，字段名与接口一致，便于同事对照抓包。
from dataclasses import dataclass, field

# typing：``Any`` 用于兼容 result 的多种包装形态；``Iterable`` 给批量入参用。
from typing import Any, Iterable

from .client import PddApiError, PddClient

__all__ = [
    "DEFAULT_MATERIAL_TYPE",
    "GOODS_MATERIAL_PATH",
    "MATERIAL_CREATE_PATH",
    "MATERIAL_DELETE_PATH",
    "MATERIAL_QUERY_PATH",
    "MATERIAL_TYPE_NAMES",
    "SHORT_TITLE_MAX_LEN",
    "SHORT_TITLE_MIN_LEN",
    "SHORT_TITLE_TYPE",
    "GoodsMaterial",
    "MaterialCenterItem",
    "MaterialError",
    "delete_material",
    "get_goods_material",
    "query_materials",
    "set_short_title",
    "upload_material",
]

# 接口路径。giraffe 是拼多多后台的一个网关前缀，与 galerie 同级。
GOODS_MATERIAL_PATH = "/giraffe/mms/material/goodsMaterialInfo"
MATERIAL_QUERY_PATH = "/giraffe/mms/material/queryByGoods"
MATERIAL_CREATE_PATH = "/giraffe/mms/material/create"
MATERIAL_DELETE_PATH = "/giraffe/mms/material/delete"

# 实测有数据的素材位。其它取值在样本商品上均返回 null，暂按「主素材位」理解。
DEFAULT_MATERIAL_TYPE = 1

# 素材位编号 → 名称。**权威来源**：商品编辑页 JS 模块 `SgsJ` 里的枚举
#   MATERIAL_TYPE: WHITE=1 MAIN=2 LONG=3 TITLE=4 SCENE=5 MODEL=6 TRANSPARENT=7
# 与素材中心的 type_list=[1,3,4,5,7,6] 完全自洽（列表默认不查 MAIN=2）。
MATERIAL_TYPE_NAMES: dict[int, str] = {
    1: "白底图",
    2: "主图",
    3: "长图",
    4: "短标题",
    5: "场景图",
    6: "模特白底图",
    7: "透明图",
}

# 审核状态枚举（同一模块 `MATERIAL_CHECK_STATUS`）：
#   1=AUDITING 审核中 2=PASSED 通过 3=REJECTED 驳回
#   101=APPEAL_AUDITING 申诉中 102=APPEAL_PASSED 申诉通过 103=APPEAL_REJECTED 申诉驳回
#   201=SPOT_AUDIT_REJECTED 抽检驳回
MATERIAL_CHECK_STATUS_NAMES: dict[int, str] = {
    1: "审核中",
    2: "审核通过",
    3: "审核驳回",
    101: "申诉中",
    102: "申诉通过",
    103: "申诉驳回",
    201: "抽检驳回",
}

# 短标题素材位 = MATERIAL_TYPE.TITLE = 4。
# 依据：商品编辑页 JS 里的权威枚举（模块 SgsJ）——
#   MATERIAL_TYPE: WHITE=1 MAIN=2 LONG=3 TITLE=4 SCENE=5 MODEL=6 TRANSPARENT=7
# 实测：POST material/create {goods_id, type:4, content:"8~20 字", source:4}
# 返回 success + 素材 ID，回查 queryByGoods 能看到 type=4(type_name=短标题)。
SHORT_TITLE_TYPE = 4

# 短标题长度约束（来自错误码 1000132 的文案：8~20 个字）。
SHORT_TITLE_MIN_LEN = 8
SHORT_TITLE_MAX_LEN = 20


class MaterialError(PddApiError):
    """素材信息读取失败（参数校验失败 / 响应结构异常）。"""


@dataclass(frozen=True)
class GoodsMaterial:
    """某个商品在某个素材位上的当前状态。"""

    # 最新提交的素材 ID；None 表示这个商品在该素材位还没有素材。
    latest_material_id: int | None = None
    # 最新素材的 CDN 地址（img.pddpic.com）。
    latest_material: str | None = None
    # 审核状态码，实测 0 = 待审/未出结果。
    check_status: int | None = None
    # 审核意见，未通过时有文案。
    check_comment: str | None = None
    # 已上线素材地址，None = 未生效到线上。
    online_material: str | None = None
    # 原始响应，排查时用（不参与比较与日志脱敏）。
    raw: dict[str, Any] | None = None

    @property
    def has_material(self) -> bool:
        """该素材位是否已经有素材。"""
        return bool(self.latest_material)

    @property
    def is_online(self) -> bool:
        """是否已经有线上生效的素材。"""
        return bool(self.online_material)


def get_goods_material(
    client: PddClient,
    goods_id: int,
    *,
    type_: int = DEFAULT_MATERIAL_TYPE,
) -> GoodsMaterial:
    """读取商品素材信息（只读，无副作用）。

    ``goods_id`` 不存在或无素材时不报错，返回字段全 ``None`` 的对象——这是
    接口本身的行为（实测 ``goods_id=0`` / ``1`` / 不存在的 id 都是这样），
    调用方用 ``has_material`` 判断即可，不要靠异常区分。
    """
    body = client.api_post(
        GOODS_MATERIAL_PATH,
        json_body={"goods_id": int(goods_id), "type": int(type_)},
    )
    if not isinstance(body, dict):
        raise MaterialError("goodsMaterialInfo 返回的不是 JSON 对象", body={})

    result = body.get("result")
    # 两种空形态都要当「没有素材」处理：result 为 None，或 result 里字段全 None。
    if not isinstance(result, dict):
        return GoodsMaterial(raw=body)

    return GoodsMaterial(
        latest_material_id=result.get("latest_material_id"),
        latest_material=result.get("latest_material"),
        check_status=result.get("check_status"),
        check_comment=result.get("check_comment"),
        online_material=result.get("online_material"),
        raw=body,
    )


# ─────────────────────────────────────────────── 素材中心（列表 / 写入）


@dataclass
class MaterialCenterItem:
    """素材中心里的一条素材记录（``material_check_vos`` 展开后的一项）。"""

    goods_id: int
    type_: int
    type_name: str = ""
    # 图片类是 CDN URL；短标题类是可读文案。
    content: str = ""
    material_id: int = 0
    # 1=待审 2=通过 3=驳回（按实测样本：通过的商品都是 2）
    check_status: int = 0
    check_comment: str = ""
    online_material: str = ""

    @property
    def is_short_title(self) -> bool:
        return self.type_ == SHORT_TITLE_TYPE

    @classmethod
    def from_api(cls, goods_id: int, type_: int, raw: dict[str, Any]) -> "MaterialCenterItem":
        return cls(
            goods_id=goods_id,
            type_=type_,
            type_name=str(raw.get("type_name") or MATERIAL_TYPE_NAMES.get(type_, "")),
            content=str(raw.get("content") or ""),
            material_id=int(raw.get("id") or 0),
            check_status=int(raw.get("check_status") or 0),
            check_comment=str(raw.get("check_comment") or ""),
            online_material=str(raw.get("online_material") or ""),
        )


def query_materials(
    client: PddClient,
    *,
    page: int = 1,
    page_size: int = 10,
    type_list: Iterable[int] | None = None,
    order_by: str = "id:desc",
    is_onsale: int | None = 1,
    sold_out: int | None = 0,
    goods_name: str | None = None,
    goods_id: int | None = None,
) -> tuple[int, list[MaterialCenterItem]]:
    """素材中心列表。返回 ``(total, items)``。

    响应形态实测::

        {"total": 2047, "material_vos": [
           {"goods_search_info_vo": {...},
            "material_check_vos": {"1": {type:1, type_name:"白底图", check_status:2, ...}}}
        ]}

    ``material_check_vos`` 是「素材位编号 → 该位记录」，所以这里拍平成列表，
    方便按 type 取值判断某商品有没有短标题。
    """
    body: dict[str, Any] = {
        "page": page,
        "page_size": page_size,
        "type_list": list(type_list or [1, 3, 4, 5, 7, 6]),
        "order_by": order_by,
    }
    if is_onsale is not None:
        body["is_onsale"] = is_onsale
    if sold_out is not None:
        body["sold_out"] = sold_out
    if goods_name:
        body["goods_name"] = goods_name
    if goods_id:
        body["goods_id"] = int(goods_id)

    data = client.api_post(MATERIAL_QUERY_PATH, json_body=body)
    result = data.get("result") or {}
    items: list[MaterialCenterItem] = []
    for vo in result.get("material_vos") or []:
        info = vo.get("goods_search_info_vo") or {}
        gid = int(info.get("goods_id") or 0)
        for type_key, raw in (vo.get("material_check_vos") or {}).items():
            if not raw:
                continue
            try:
                type_int = int(type_key)
            except (TypeError, ValueError):
                continue
            items.append(MaterialCenterItem.from_api(gid, type_int, raw))
    return int(result.get("total") or 0), items


def upload_material(
    client: PddClient,
    goods_id: int,
    *,
    type_: int,
    content: str,
    source: int = 4,
    mall_file_id: str | None = None,
) -> dict[str, Any]:
    """写入一个素材位（图片 URL 或短标题文案）。

    :param source: 前端固定传 4（商品素材页人工上传）。别改成别的值。
    :param content: 图片类是 CDN URL；短标题类是 8~20 个字。

    该接口有频率限制（历史实测 ``40002 操作太过频繁``），
    ``PddClient`` 的限流退避会自动重试；仍失败就隔几分钟再来。
    """
    body: dict[str, Any] = {
        "goods_id": int(goods_id),
        "type": int(type_),
        "content": content,
        "source": int(source),
    }
    if mall_file_id:
        body["mall_file_id"] = mall_file_id
    return client.api_post(MATERIAL_CREATE_PATH, json_body=body)


def delete_material(client: PddClient, material_id: int) -> dict[str, Any]:
    """删除一条素材记录（按素材 ID）。"""
    return client.api_post(MATERIAL_DELETE_PATH, json_body={"id": int(material_id)})


def set_short_title(
    client: PddClient,
    goods_id: int,
    title: str,
    *,
    type_: int = SHORT_TITLE_TYPE,
) -> dict[str, Any]:
    """给商品写「素材中心短标题」。

    为什么需要它：``commit/submit`` 报 ``1000132 素材中心短标题长度需介于8~20个字``
    时，改 ``edit`` 请求体里的 ``tiny_name`` 是无效的——该校验读的是素材中心这条
    记录。这里按前端写法提交 ``{goods_id, type, content, source:4}``。

    长度按平台文案先做本地校验（8~20 个字符），省一次必然失败的请求。
    """
    text = (title or "").strip()
    if not (SHORT_TITLE_MIN_LEN <= len(text) <= SHORT_TITLE_MAX_LEN):
        raise MaterialError(
            f"短标题长度需 {SHORT_TITLE_MIN_LEN}~{SHORT_TITLE_MAX_LEN} 个字符"
            f"（当前 {len(text)}）：{text!r}",
            body={},
        )
    return upload_material(client, goods_id, type_=type_, content=text)


# ──────────────────────────────────────────────────────────────
# 商品编辑页的素材登记（createDraft）
#
# 为什么需要另一条路径
# --------------------
# ``upload_material`` 走的是 ``/material/create`` + ``source=4``，
# 那是**商品素材页人工上传**的形态。而上架流程走的是**商品编辑页**，
# 前端调的是另一个接口（2026-12-07 抓包确认）：
#
#     POST /giraffe/mms/material/createDraft
#     {
#       "content":  "https://pfs.pinduoduo.com/L90k...jpeg",  # 图床 URL
#       "type":     1,            # 1 = 白底图
#       "source":   2,            # 2 = 直接给图床 URL（非本地上传）
#       "cat_id_1": 14740,        # 四级类目逐级给
#       "cat_id_2": 14754,
#       "cat_id_3": 23205,
#       "cat_id_4": null,         # 三级体系下恒 null，传 0 会被判类目不完整
#       "goods_id": 1039355475550
#     }
#
# **不登记会怎样**：白底图只写进 ``goodsCommit/action/edit`` 的
# ``prefillWhitePic`` 字段，保存能成功、商品能上架，但素材中心里没有这条记录
# —— 后台「商品素材」位置是空的，等于没传（2026-12-07 实测确认）。
# ──────────────────────────────────────────────────────────────

# 商品编辑页的素材登记（写）。
MATERIAL_CREATE_DRAFT_PATH = "/giraffe/mms/material/createDraft"

# ``source``：编辑页上传拿的是图床 URL，固定 2。
# 注意与 ``upload_material`` 的默认值 4（素材页人工上传）不同，别混用。
EDIT_PAGE_SOURCE = 2


def _edit_page_cat_ids(cat_ids: list[int] | tuple[int, ...] | None) -> dict[str, Any]:
    """把 4 段 ``cat_ids`` 摊成素材接口要的 ``cat_id_1..4``。

    两种表示别混用：
    - ``goodsCommit/action/edit`` 要 ``[一级, 二级, 三级, 0]``（第 4 位是数字 0）；
    - 素材接口要**四个独立键**，且第 4 个是 ``null``——传 0 会被判类目不完整。

    抓包里 ``cat_id_4`` 就是 ``null``，这里照抄。
    """
    seq: list[Any] = list(cat_ids or [])
    while len(seq) < 4:
        seq.append(None)
    return {
        "cat_id_1": seq[0],
        "cat_id_2": seq[1],
        "cat_id_3": seq[2],
        "cat_id_4": None,
    }


def create_draft_material(
    client: PddClient,
    goods_id: int,
    *,
    content: str,
    type_: int = DEFAULT_MATERIAL_TYPE,
    cat_ids: list[int] | tuple[int, ...] | None = None,
) -> dict[str, Any]:
    """商品编辑页登记一条素材（``material/createDraft``）。

    :param goods_id: 商品 id，必须先 ``create_new`` 拿到
    :param content: 图床 URL（``galerie.store_image`` 的产物）
    :param type_: 素材类型，默认 1（白底图）
    :param cat_ids: 四级类目；不给就只传 ``goods_id``
    """
    text = str(content or "").strip()
    if not text.startswith(("http://", "https://")):
        raise MaterialError(
            "createDraft 的 content 必须是图床 URL，收到: %r" % (content,), body={}
        )
    body: dict[str, Any] = {
        "content": text,
        "type": int(type_),
        "source": EDIT_PAGE_SOURCE,
        "goods_id": int(goods_id),
    }
    body.update(_edit_page_cat_ids(cat_ids))
    return client.api_post(MATERIAL_CREATE_DRAFT_PATH, json_body=body)


def register_white_pic(
    client: PddClient,
    goods_id: int,
    *,
    url: str,
    cat_ids: list[int] | tuple[int, ...] | None = None,
    verify: bool = True,
) -> dict[str, Any]:
    """白底图登记一步到位：``createDraft`` →（可选）``goodsMaterialInfo`` 回读。

    :param verify: 登记完立刻回读确认。回读失败不算登记失败（素材中心有缓存
        延迟），只在结果里标 ``verified=False``。

    :return: ``{"ok": bool, "created": ..., "verify": ..., "verified": bool}``
    """
    result: dict[str, Any] = {
        "ok": False,
        "created": None,
        "verify": None,
        "verified": False,
    }
    result["created"] = create_draft_material(
        client, goods_id, content=url, cat_ids=cat_ids
    )
    result["ok"] = True
    if not verify:
        return result

    try:
        info = get_goods_material(client, goods_id, type_=DEFAULT_MATERIAL_TYPE)
        result["verify"] = info
        # 判定宽松：回读里能看到这张图的文件名片段就算登记成功。
        # 不猜具体字段名——不同类目返回结构不一样，硬判会误报。
        tail = url.rsplit("/", 1)[-1][:24]
        result["verified"] = tail in str(info.get("result") or "")
    except Exception as exc:  # noqa: BLE001 — 回读失败只记录，不影响登记结论
        result["verify"] = {"error": "%s: %s" % (type(exc).__name__, exc)}
    return result

