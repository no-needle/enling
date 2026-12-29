# -*- coding: utf-8 -*-
"""商品详情装修（商详 floor）保存：把详情页图片按楼层写进 ``decoration/commit/save``。

接口事实（2026-12-04 抓包对齐）
------------------------------
::

    POST https://mms.pinduoduo.com/glide/forward/gorse/mms/goods/decoration/commit/save
    body = {
      "goods_id": 1038159487501,
      "goods_commit_id": 207921988723,
      "decoration_floor_list": [
        {"type": "image",
         "content_list": [
            {"img_url": "https://pfs.pinduoduo.com/...jpeg",
             "file_id": null, "width": 984, "height": 1500}
         ]},
        ...
      ]
    }

要点：

- 楼层是**有序数组**，详情页从上往下按顺序渲染；一个 ``type=image`` 楼层放一张图；
- ``width`` / ``height`` 必须是**真实像素**（前台按它算占位高度，写错会变形甚至保存被拒）；
- 图片必须是拼多多图床地址（``pfs.pinduoduo.com`` / ``img.pddpic.com``）：本地图先走
  :class:`pdd.galerie.PddGalerie` 上传，再拿返回的 URL 组楼层；
- 需要 ``anti-content``（走 :class:`pdd.client.PddClient` 现采）与同源 ``referer``；
- ``file_id`` 传 ``null`` 即可，前台新建的楼层就是这个值。

和 ``gallery``（``type=2`` 详情图）是两条不同的链路：
``gallery`` 决定 submit 的「详情图 1~100 张」校验，商详装修只影响商品详情页展示。
两者都要填时各调各的（见 docs/README「详情图到底在哪」）。
"""

from __future__ import annotations

# json：上报/日志里打印楼层摘要。
import json

# time：生成 preview_key（毫秒时间戳字符串）。前端也是这么造的。
import time

# Path：本地图片路径。
from pathlib import Path

# typing：入参标注。
from typing import Any, Iterable, Sequence

from pdd.client import PddApiError, PddClient
from pdd.galerie import PddGalerie

__all__ = [
    "DECORATION_SAVE_PATH",
    "DECORATION_PREVIEW_PATH",
    "DECORATION_QUERY_PATHS",
    "FLOOR_ID_BASE",
    "DecorationError",
    "image_floor",
    "image_size",
    "save_image_floors",
    "query_decoration",
]

# 前台「保存商详」调的就是这个 forward 路径（不是 /gorse/... 直连）。
DECORATION_SAVE_PATH = "/glide/forward/gorse/mms/goods/decoration/commit/save"
# 保存完紧接着生成预览（用同一个 ``preview_key``）。不调它详情页渲染不出来。
DECORATION_PREVIEW_PATH = "/glide/forward/gorse/mms/goods/decoration/preview"
# 读回商详：forward 与直连都试一遍（两者在不同版本里切换过）。
DECORATION_QUERY_PATHS = (
    "/glide/forward/gorse/mms/goods/decoration/commit/query/V2",
    "/gorse/mms/goods/decoration/commit/query/V2",
)

# 楼层 ``floor_id`` 的固定基准值。
#
# 2026-12-07 抓包（goods_id=1039365859974，19 层详情图）：**所有楼层的 floor_id
# 全都是同一个值 126389800000**，不是递增。早先按 ``基准 + priority`` 递增生成，
# 与前端行为不符——楼层 id 只是本地占位，服务端按数组顺序落库。
FLOOR_ID_BASE = 126389800000


class DecorationError(Exception):
    """商详装修保存失败（楼层为空 / 图片尺寸量不出 / 服务端拒绝）。"""


def image_size(target: str | Path) -> tuple[int, int]:
    """读图片真实宽高（``(width, height)``）。

    三条路依次尝试：

    1. **Pillow** —— 只读文件头，最快；
    2. **OpenCV** —— requirements 里一直有，兜底；
    3. **纯标准库解析文件头**（``image_prep.image_size_header``）——
       JPEG 的 SOFn 段 / PNG 的 IHDR 段。

    第 3 条是 2026-12-09 加的：测试机既没 Pillow 也没能用的 cv2，于是 15 张
    详情图全部报「量不出图片宽高」被跳过，``decorationDetail`` 楼层一张都没
    提交。读文件头只依赖标准库，任何环境都跑得通——**不猜尺寸**，猜错前台
    占位高度会跟着错。
    """
    path = Path(target)
    if not path.is_file():
        raise DecorationError(f"图片不存在: {path}")
    try:
        from PIL import Image

        with Image.open(path) as img:
            return int(img.width), int(img.height)
    except Exception:  # noqa: BLE001 — 换 OpenCV 再试
        pass
    try:
        import cv2

        image = cv2.imread(str(path))
        if image is not None:
            height, width = image.shape[:2]
            return int(width), int(height)
    except Exception:  # noqa: BLE001
        pass
    # 标准库兜底：JPEG/PNG 文件头里就有宽高，读几十字节即可
    try:
        from .image_prep import image_size_header

        return image_size_header(path)
    except Exception:  # noqa: BLE001
        pass
    raise DecorationError(f"量不出图片宽高: {path}")


def image_floor(
    url: str,
    width: int,
    height: int,
    *,
    floor_id: int = 0,
    priority: int = 0,
) -> dict[str, Any]:
    """一个 ``DecImage`` 楼层，形状**逐字段对齐前端抓包**。

    2026-12-05 从商家后台真实保存请求里抄下来的结构：

    .. code-block:: json

        {"floor_id": 126389804114, "key": "DecImage", "type": "image",
         "priority": 0,
         "content_list": [{"img_url": "...", "file_id": null,
                           "height": 1200, "width": 1200,
                           "file_status": null, "goods_id": null, ...}],
         "check_status": null, "check_id": null, "check_name": null,
         "comment": null, "if_have_template": null, "floor_status": null,
         "template_id": null, "template_type": null, "template_json": null}

    为什么要把那一堆 null 也带上：这个数组**整体**会写进
    ``goodsCommit/action/edit`` 的 body（字段名 ``decorationDetail``），
    服务端按前端结构反序列化；缺键时部分字段会被判成「未知楼层」直接丢弃。

    :param floor_id: 平台给楼层分配的 id。新建商品时前端也是本地递增生成的，
        不是服务端下发；传 0 时本函数按 ``priority`` 造一个稳定的假 id。
    :param priority: 楼层顺序，0 开始。
    """
    if not str(url or "").startswith("http"):
        raise DecorationError(f"楼层图片必须是 http(s) 地址: {url!r}")
    if int(width) <= 0 or int(height) <= 0:
        raise DecorationError(f"楼层图片宽高必须为正: {width}x{height}")
    # 前端新楼层用「基准 + 序号」造 id，这里保持同样量级，避免服务端判成非法值。
    fid = int(floor_id) or (126389800000 + int(priority))
    return {
        "floor_id": fid,
        "key": "DecImage",
        "type": "image",
        "priority": int(priority),
        "content_list": [
            {
                "img_url": url,
                "file_id": None,
                "height": int(height),
                "width": int(width),
                "file_status": None,
                "goods_id": None,
                "goods_name": None,
                "show_price": None,
                "status": None,
                "min_on_sale_group_price": None,
                "text": None,
                "hot_zone_list": None,
                "text_module_details": None,
                "activity_sn": None,
                "combine_buy_element_dtolist": None,
            }
        ],
        "check_status": None,
        "check_id": None,
        "check_name": None,
        "comment": None,
        "if_have_template": None,
        "floor_status": None,
        "template_id": None,
        "template_type": None,
        "template_json": None,
    }


def _floor_from_item(item: Any, *, galerie: PddGalerie | None) -> dict[str, Any]:
    """把「URL + 宽高」或「本地路径」统一成一个楼层。"""
    if isinstance(item, dict):
        url = str(item.get("url") or item.get("img_url") or "").strip()
        width = int(item.get("width") or 0)
        height = int(item.get("height") or 0)
        if url and width and height:
            return image_floor(url, width, height)
        if url and not (width and height):
            raise DecorationError(f"给了 URL 但没给宽高: {url[:60]}…")
        raise DecorationError(f"楼层配置缺 url: {item!r}")

    text = str(item or "").strip()
    if not text:
        raise DecorationError("楼层图片为空")
    if text.startswith("http"):
        # 已托管的 pdd 图床地址：下载不下来量尺寸时仍要求调用方补宽高，这里只做兜底提示。
        raise DecorationError(
            f"远程图片请用 {{'url','width','height'}} 形式传: {text[:60]}…"
        )
    if galerie is None:
        raise DecorationError("传本地图片时必须给 galerie（用于上传图床）")
    path = Path(text)
    width, height = image_size(path)
    url = galerie.upload_image(path)
    return image_floor(url, width, height)


def _slim_floor(floor: dict[str, Any]) -> dict[str, Any]:
    """把 :func:`image_floor` 的完整结构裁成 ``decoration/commit/save`` 要的形状。

    2026-12-07 抓包（19 层详情图）里每一层只有三个键::

        {"type": "image", "floor_id": 126389800000,
         "content_list": [{"img_url": "...", "file_id": null,
                           "height": 1200, "width": 1200}]}

    对比 :func:`image_floor` 的产物，多了 ``key`` / ``priority`` / 十几个 null 键。
    这些多出来的键对 ``goodsCommit/action/edit`` 的 ``decorationDetail`` 是必要的
    （服务端按前端结构反序列化，缺键会被判未知楼层），但对
    ``decoration/commit/save`` 的 ``decoration_floor_list`` 是噪音——
    照抄抓包最稳，少传一个字段就可能不被识别。

    ``floor_id`` 统一用 :data:`FLOOR_ID_BASE`，不随顺序递增（抓包里 19 层全同）。
    """
    content: list[dict[str, Any]] = []
    for item in floor.get("content_list") or []:
        if not isinstance(item, dict):
            continue
        content.append(
            {
                "img_url": item.get("img_url"),
                "file_id": item.get("file_id"),
                "height": item.get("height"),
                "width": item.get("width"),
            }
        )
    return {
        "type": floor.get("type") or "image",
        "floor_id": FLOOR_ID_BASE,
        "content_list": content,
    }


def save_image_floors(
    client: PddClient,
    *,
    goods_id: int,
    goods_commit_id: str | int,
    images: Sequence[Any] | Iterable[Any],
    galerie: PddGalerie | None = None,
    preview_key: str | None = None,
    generate_preview: bool = True,
) -> dict[str, Any]:
    """按顺序写入详情页图片楼层，返回服务端原始响应。

    :param images: 每项可以是
        - ``{"url": "https://pfs.pinduoduo.com/...", "width": 984, "height": 1500}``
        - 本地文件路径（会先上传图床并自动量宽高）
    :param galerie: 传本地路径时必需；``client`` 已登录时默认 ``PddGalerie(client)``
    :param preview_key: 毫秒时间戳字符串。抓包里前端自己生成、保存和预览共用同一个值。
        不传就现造一个。
    :param generate_preview: 保存成功后接着调 ``decoration/preview``。
        **这一步不能少**：只 save 不 preview，楼层进了库但详情页渲染不出来。

    **2026-12-07 修正的三处**（对照真实抓包）：

    1. body 里补 ``preview_key`` —— 早先完全没传；
    2. 楼层用 :func:`_slim_floor` 裁剪成抓包形状（去掉 priority 等多余键、
       ``floor_id`` 统一）；
    3. 保存后补 ``decoration/preview`` 调用，与保存共用同一个 ``preview_key``。
    """
    floors = [_slim_floor(_floor_from_item(item, galerie=galerie)) for item in images or []]
    if not floors:
        raise DecorationError("没有任何图片楼层可保存")

    key = str(preview_key or "").strip()
    if not key:
        # 前端用的是毫秒时间戳字符串（抓包值 1796630754457）
        key = str(int(time.time() * 1000))

    body = {
        "goods_id": int(goods_id),
        "goods_commit_id": int(goods_commit_id),
        "decoration_floor_list": floors,
        "preview_key": key,
    }
    try:
        data = client.api_post(DECORATION_SAVE_PATH, json_body=body)
    except PddApiError as exc:
        raise DecorationError(f"商详保存失败: {exc}") from exc

    if generate_preview:
        try:
            preview = client.api_post(
                DECORATION_PREVIEW_PATH,
                json_body={
                    "goods_commit_id": int(goods_commit_id),
                    "goods_id": int(goods_id),
                    "preview_key": key,
                },
            )
            if isinstance(data, dict):
                data["_preview"] = preview
        except PddApiError as exc:
            # 预览生成失败不等于楼层没写进去——把原因挂上，让调用方决定是否在意
            if isinstance(data, dict):
                data["_preview_error"] = str(exc)
    return data


def query_decoration(
    client: PddClient,
    *,
    goods_id: int,
    goods_commit_id: str | int,
) -> dict[str, Any]:
    """读回商详（用于保存后确认楼层数）。返回 ``result`` 字典。"""
    body = {"goods_id": int(goods_id), "goods_commit_id": int(goods_commit_id)}
    last: Exception | None = None
    for path in DECORATION_QUERY_PATHS:
        try:
            data = client.api_post(path, json_body=body)
            return dict(data.get("result") or {})
        except PddApiError as exc:  # 40010 未知URL 就换下一个路径
            last = exc
            continue
    raise DecorationError(f"读取商详失败: {last}")


def summarize_floors(result: dict[str, Any]) -> dict[str, Any]:
    """把读回的商详压成摘要（调试/报告用）。"""
    floors = list((result or {}).get("floor_list") or (result or {}).get("decoration_floor_list") or [])
    image_floors = [f for f in floors if f.get("key") == "DecImage" or f.get("type") == "image"]
    return {
        "floors": len(floors),
        "image_floors": len(image_floors),
        "keys": sorted({str(f.get("key") or f.get("type")) for f in floors}),
        "first_image": (
            ((image_floors[0].get("content_list") or [{}])[0].get("img_url") or "")[:80]
            if image_floors
            else ""
        ),
    }


def dump_floor_plan(images: Sequence[Any]) -> str:
    """把楼层计划打成一行 JSON（写日志用，不含长 URL 全量）。"""
    plan = []
    for index, item in enumerate(images or [], start=1):
        if isinstance(item, dict):
            plan.append({
                "no": index,
                "url": str(item.get("url") or item.get("img_url") or "")[:48],
                "size": f"{item.get('width')}x{item.get('height')}",
            })
        else:
            plan.append({"no": index, "path": str(item)[-40:]})
    return json.dumps(plan, ensure_ascii=False)
