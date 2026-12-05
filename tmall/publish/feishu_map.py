# -*- coding: utf-8 -*-
"""飞书 prepare 字段 → 天猫纯接口上架参数。

设计取舍
--------
- 对齐影刀 process61「配置上架信息」：标题 / 类目路径 / 品牌 / 运费名 /
  属性模版 / 规格 / 素材附件，全部规范成下游 ``form_build`` 可消费的结构。
- **不扩** ``common/``：映射与缺省联调值放业务包；素材下载复用已有
  ``common.feishu.media.FeishuMediaClient``。
- 飞书字段常是「文本 / 列表 / 附件对象」混排；统一用 ``field_text`` 抽字符串。
- 属性模版 / 规格模版若未在 prepare 里展开：本轮用类目联调默认值，并在
  ``defaults_used`` 标明「飞书未给、联调默认」，避免 silent 假数据。

相关知识点
----------
- 飞书多维表附件：``file_token`` + ``extra=bitablePerm`` 才能稳定下载
- 影刀「上架属性」键常带 ``*`` 号；写入天猫前要去掉，再按页面属性名匹配
"""

from __future__ import annotations

# os：读 FEISHU_* / TMALL_FEISHU_*。常用 API：os.getenv。
import os

# re：拆「完整类目」路径（> / › 等分隔）。
import re

# Path：素材落盘目录。
from pathlib import Path

# typing：映射结果标注。
from typing import Any

# urllib.parse.quote：拼 medias download 的 extra 查询串。
from urllib.parse import quote

# FeishuMediaClient：多维表附件下载（先 medias，失败再 extra_url）。
from common.feishu.media import FeishuMediaClient

# 讲解：PublishError 复用类目页错误类型，任务层统一捕获。
from .category_page import PublishError

__all__ = [
    "field_text",
    "parse_category_path",
    "strip_attr_star",
    "map_prepare_to_publish",
    "download_main_image",
    "DEFAULT_PROBE_ATTRS",
]


# 联调样本 catId=121414004（本色刀纸）飞书未给的打星属性默认值。
# value/text 对齐发布页 dataSource；改类目时勿照搬。
DEFAULT_PROBE_ATTRS: dict[str, Any] = {
    "是否有护翼": {"value": 21959, "text": "否"},
    "产品类型": {"value": 6174474, "text": "产妇卫生巾"},
    "适用场景": [{"value": 19544012, "text": "产后护理"}],
}


def field_text(val: Any) -> str:
    """把飞书字段值收成单行文本（字符串 / 列表首项 / dict.text）。"""
    if val is None:
        return ""
    if isinstance(val, str):
        return val.strip()
    if isinstance(val, list) and val:
        first = val[0]
        if isinstance(first, dict):
            return str(
                first.get("text") or first.get("name") or first.get("title") or ""
            ).strip()
        return str(first).strip()
    if isinstance(val, dict):
        return str(
            val.get("text") or val.get("name") or val.get("title") or ""
        ).strip()
    return str(val).strip()


def parse_category_path(raw: str) -> list[str]:
    """``完整类目`` → 各级中文名列表。

    支持 ``a>b>c`` / ``a › b › c`` / 全角 ``＞``；去掉空白空段。
    """
    text = (raw or "").strip()
    if not text:
        return []
    parts = re.split(r"\s*[>＞›]\s*", text)
    return [p.strip() for p in parts if p and p.strip()]


def strip_attr_star(name: str) -> str:
    """属性模版键去首尾 ``*`` 与空白，对齐页面 label。"""
    return str(name or "").strip().strip("*").strip()


def _normalize_attrs(raw: Any) -> dict[str, Any]:
    """上架属性：dict 或 list[{页面属性名,值}] → {去星名: 值}。"""
    out: dict[str, Any] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            name = strip_attr_star(str(key))
            if name:
                out[name] = value
        return out
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            name = strip_attr_star(
                str(
                    row.get("页面属性名")
                    or row.get("属性名")
                    or row.get("name")
                    or ""
                )
            )
            if not name:
                continue
            out[name] = row.get("值", row.get("value", row.get("属性值")))
    return out


def _normalize_skus(raw: Any) -> list[dict[str, Any]]:
    """规格模版行 → [{price, quantity, outer_id, ...}]。"""
    rows: list[Any]
    if isinstance(raw, list):
        rows = raw
    elif isinstance(raw, dict):
        rows = [raw]
    else:
        return []
    skus: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        price = row.get("价格") or row.get("price") or row.get("一口价")
        qty = row.get("库存") or row.get("quantity") or row.get("数量")
        outer = (
            row.get("商家编码")
            or row.get("outer_id")
            or row.get("outerId")
            or row.get("编码")
            or ""
        )
        item: dict[str, Any] = {
            "price": _to_number(price, default=None),
            "quantity": _to_number(qty, default=None),
            "outer_id": str(outer or "").strip(),
            "raw": row,
        }
        skus.append(item)
    return skus


def _to_number(val: Any, *, default: float | int | None) -> float | int | None:
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return val
    text = str(val).strip().replace(",", "")
    try:
        if "." in text:
            return float(text)
        return int(text)
    except ValueError:
        return default


def _attachment_extra_url(att: dict[str, Any]) -> str | None:
    """优先附件自带 url；否则用 token + extra 拼 medias 回退地址。"""
    url = str(att.get("url") or "").strip()
    if url:
        return url
    extra = str(att.get("extra") or "").strip()
    token = str(
        att.get("attachmentToken")
        or att.get("file_token")
        or att.get("id")
        or ""
    ).strip()
    if extra and token:
        return (
            "https://open.feishu.cn/open-apis/drive/v1/medias/"
            f"{token}/download?extra={quote(extra, safe='')}"
        )
    return None


def _iter_attachments(task: dict[str, Any], *field_names: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in field_names:
        for att in task.get(name) or []:
            if isinstance(att, dict):
                out.append(att)
    return out


def pick_main_image_attachment(task: dict[str, Any]) -> dict[str, Any]:
    """优先「素材主图」图片；否则白底参考图。"""
    for att in _iter_attachments(task, "素材主图", "产品白底图（参考）"):
        name = str(att.get("name") or "").lower()
        mime = str(att.get("mimeType") or "").lower()
        token = (
            att.get("attachmentToken")
            or att.get("file_token")
            or att.get("id")
        )
        if not token:
            continue
        if name.endswith((".jpg", ".jpeg", ".png", ".webp")) or mime.startswith(
            "image/"
        ):
            return att
    raise PublishError("飞书 task_params 无可用主图附件（素材主图/白底图）")


def download_main_image(
    task: dict[str, Any],
    *,
    workdir: str | Path,
) -> Path:
    """下载主图到 workdir；多维表附件带 bitablePerm extra。"""
    dest_dir = Path(workdir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    att = pick_main_image_attachment(task)
    token = str(
        att.get("attachmentToken") or att.get("file_token") or att.get("id") or ""
    ).strip()
    name = str(att.get("name") or "main.jpg").replace("/", "_")
    dest = dest_dir / name
    if dest.is_file() and dest.stat().st_size > 0:
        return dest

    app_id = (os.getenv("FEISHU_APP_ID") or "").strip()
    app_secret = (os.getenv("FEISHU_APP_SECRET") or "").strip()
    if not app_id or not app_secret:
        raise PublishError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET，无法下载素材")
    client = FeishuMediaClient(app_id=app_id, app_secret=app_secret)
    client.download_file(token, dest, extra_url=_attachment_extra_url(att))
    return dest


def map_prepare_to_publish(
    task_params: dict[str, Any],
    *,
    workdir: str | Path | None = None,
    download_media: bool = True,
) -> dict[str, Any]:
    """把 prepare / task_params 规范成上架映射结果。

    返回字段（下游固定读这些键）::

        title / shopping_title / category_path / brand / freight_name
        attrs / skus / media{main_path, attachments} / defaults_used / raw
    """
    if not isinstance(task_params, dict) or not task_params:
        raise PublishError("task_params 为空，无法映射上架参数")

    defaults_used: list[str] = []
    title = field_text(task_params.get("链接长标题")) or field_text(
        task_params.get("产品短标题")
    )
    if not title:
        raise PublishError("飞书缺少标题（链接长标题 / 产品短标题）")
    shopping = field_text(task_params.get("产品短标题")) or title

    cat_raw = field_text(task_params.get("完整类目"))
    category_path = parse_category_path(cat_raw)
    if not category_path:
        raise PublishError("飞书缺少完整类目路径")

    brand = field_text(task_params.get("品牌"))
    if not brand:
        brand = "哇爱"
        defaults_used.append("品牌：飞书未给、联调默认=哇爱")

    freight_name = field_text(
        task_params.get("运费模版") or task_params.get("运费模板")
    )

    attrs = _normalize_attrs(
        task_params.get("上架属性") or task_params.get("属性模版")
    )
    for name, value in DEFAULT_PROBE_ATTRS.items():
        if name not in attrs:
            attrs[name] = value
            defaults_used.append(f"属性「{name}」：飞书未给、联调默认")

    skus = _normalize_skus(
        task_params.get("规格模板_list")
        or task_params.get("规格模版_list")
        or task_params.get("规格模板")
    )
    if not skus:
        skus = [{"price": 99, "quantity": 1, "outer_id": "", "raw": {}}]
        defaults_used.append("规格：飞书未给、联调默认 price=99 quantity=1")
    else:
        for sku in skus:
            if sku.get("price") in (None, 0, 0.0):
                sku["price"] = 99
                defaults_used.append("规格价格：飞书未给、联调默认=99")
            if sku.get("quantity") in (None,):
                sku["quantity"] = 1
                defaults_used.append("规格库存：飞书未给、联调默认=1")

    media: dict[str, Any] = {
        "main_path": None,
        "zip_attachments": _iter_attachments(task_params, "素材压缩包", "素材"),
        "image_attachments": _iter_attachments(
            task_params, "素材主图", "产品白底图（参考）"
        ),
    }
    if download_media:
        root = Path(workdir) if workdir else Path("logs") / "tmall_publish_media"
        media["main_path"] = str(download_main_image(task_params, workdir=root))
        media["workdir"] = str(root)

    return {
        "title": title,
        "shopping_title": shopping,
        "category_path": category_path,
        "category_path_raw": cat_raw,
        "brand": brand,
        "freight_name": freight_name,
        "attrs": attrs,
        "skus": skus,
        "media": media,
        "defaults_used": defaults_used,
        "product_name": field_text(task_params.get("销售产品")),
        "raw": task_params,
    }
