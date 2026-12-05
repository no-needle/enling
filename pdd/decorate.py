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

# Path：本地图片路径。
from pathlib import Path

# typing：入参标注。
from typing import Any, Iterable, Sequence

from pdd.client import PddApiError, PddClient
from pdd.galerie import PddGalerie

__all__ = [
    "DECORATION_SAVE_PATH",
    "DECORATION_QUERY_PATHS",
    "DecorationError",
    "image_floor",
    "image_size",
    "save_image_floors",
    "query_decoration",
]

# 前台「保存商详」调的就是这个 forward 路径（不是 /gorse/... 直连）。
DECORATION_SAVE_PATH = "/glide/forward/gorse/mms/goods/decoration/commit/save"
# 读回商详：forward 与直连都试一遍（两者在不同版本里切换过）。
DECORATION_QUERY_PATHS = (
    "/glide/forward/gorse/mms/goods/decoration/commit/query/V2",
    "/gorse/mms/goods/decoration/commit/query/V2",
)


class DecorationError(Exception):
    """商详装修保存失败（楼层为空 / 图片尺寸量不出 / 服务端拒绝）。"""


def image_size(target: str | Path) -> tuple[int, int]:
    """读图片真实宽高（``(width, height)``）。

    先试 Pillow（只读文件头，快），没有再退 OpenCV；两条都拿不到就抛
    :class:`DecorationError`——**不猜尺寸**，猜错前台占位高度会错。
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
    raise DecorationError(f"量不出图片宽高: {path}")


def image_floor(url: str, width: int, height: int) -> dict[str, Any]:
    """一个 ``type=image`` 楼层的结构（前台新建楼层就是这个形状）。"""
    if not str(url or "").startswith("http"):
        raise DecorationError(f"楼层图片必须是 http(s) 地址: {url!r}")
    if int(width) <= 0 or int(height) <= 0:
        raise DecorationError(f"楼层图片宽高必须为正: {width}x{height}")
    return {
        "type": "image",
        "content_list": [
            {"img_url": url, "file_id": None, "width": int(width), "height": int(height)}
        ],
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


def save_image_floors(
    client: PddClient,
    *,
    goods_id: int,
    goods_commit_id: str | int,
    images: Sequence[Any] | Iterable[Any],
    galerie: PddGalerie | None = None,
) -> dict[str, Any]:
    """按顺序写入详情页图片楼层，返回服务端原始响应。

    :param images: 每项可以是
        - ``{"url": "https://pfs.pinduoduo.com/...", "width": 984, "height": 1500}``
        - 本地文件路径（会先上传图床并自动量宽高）
    :param galerie: 传本地路径时必需；``client`` 已登录时默认 ``PddGalerie(client)``
    """
    floors = [_floor_from_item(item, galerie=galerie) for item in images or []]
    if not floors:
        raise DecorationError("没有任何图片楼层可保存")
    body = {
        "goods_id": int(goods_id),
        "goods_commit_id": int(goods_commit_id),
        "decoration_floor_list": floors,
    }
    try:
        data = client.api_post(DECORATION_SAVE_PATH, json_body=body)
    except PddApiError as exc:
        raise DecorationError(f"商详保存失败: {exc}") from exc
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
