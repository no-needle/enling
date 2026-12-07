# -*- coding: utf-8 -*-
"""飞书 prepare 字段 → 天猫纯接口上架参数。

设计取舍
--------
- 对齐影刀 process61「配置上架信息」：标题 / 类目路径 / 品牌 / 运费名 /
  属性模版 / 规格 / 素材附件，全部规范成下游 ``form_build`` 可消费的结构。
- **不扩** ``common/``：映射与缺省联调值放业务包；素材下载复用已有
  ``common.feishu.media.FeishuMediaClient``。
- 飞书字段常是「文本 / 列表 / 附件对象」混排；统一用 ``field_text`` 抽字符串。
- **默认拒绝静默假数据**：缺品牌 / 缺规格 / 缺价库存直接 ``PublishError``。
  本色刀纸联调默认属性仅在 ``use_probe_defaults=True`` 时注入，并写入
  ``defaults_used``，避免换类目仍灌入「产妇卫生巾」等错品字段。
- **多规格**：飞书多叶子写入 ``skus[]``（含展示名）；``form_build`` 组装
  ``customSaleProp`` + ``sku``（对齐实抓「商品规格」单层）。

相关知识点
----------
- 飞书多维表附件：``file_token`` + ``extra=bitablePerm`` 才能稳定下载
- 影刀「上架属性」键常带 ``*`` 号；写入天猫前要去掉，再按页面属性名匹配
- 自定义销售属性叶子靠 ``custom_-1`` 挂到各 ``sku.props``，不是空 ``saleProp``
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
    "PROBE_CAT_ID",
]


# 联调样本 catId=121414004（本色刀纸）飞书未给的打星属性默认值。
# value/text 对齐发布页 dataSource；**仅** ``use_probe_defaults=True`` 时注入。
DEFAULT_PROBE_ATTRS: dict[str, Any] = {
    "是否有护翼": {"value": 21959, "text": "否"},
    "产品类型": {"value": 6174474, "text": "产妇卫生巾"},
    "适用场景": [{"value": 19544012, "text": "产后护理"}],
}

# 探针叶子类目；编排层可对照，避免非探针任务误开 use_probe_defaults。
PROBE_CAT_ID = "121414004"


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


def _sku_leaf_name(row: dict[str, Any], *, fallback: str = "") -> str:
    """规格叶子展示名：优先飞书明细名 / 展示名 / 规格参数选择。"""
    for key in (
        "规格明细名称",
        "展示名",
        "规格参数1-选择",
        "规格参数1_选择",
        "text",
        "name",
        "规格名",
    ):
        text = field_text(row.get(key))
        if text:
            return text
    return str(fallback or "").strip()


def _normalize_skus(raw: Any) -> list[dict[str, Any]]:
    """规格模版行 → [{name, price, quantity, outer_id, ...}]。

    支持：
    - 列表行（天猫直写）
    - 抖店形 ``dict``：展示名 → 叶子（含 价格 / 现货库存 / 聚水潭_编码）
    - 单行 dict（整表当一行）

    ``name`` 给 ``customSaleProp.items[].text`` / ``sku.props[].text`` 用；
    抖店 dict 的键即展示名，flatten 时写回行内，避免丢叶子文案。
    """
    rows: list[Any] = []
    if isinstance(raw, list):
        rows = raw
    elif isinstance(raw, dict) and raw:
        # 抖店 flatten 叶子：值是含「价格」等的 dict；键是展示名。
        values = list(raw.values())
        if values and all(isinstance(v, dict) for v in values):
            leaf_like = any(
                ("价格" in v or "price" in v or "现货库存" in v or "库存" in v)
                for v in values
            )
            if leaf_like:
                rows = []
                for key, value in raw.items():
                    leaf = dict(value)
                    # 键优先作为展示名；行内已有明细名则不覆盖。
                    if not _sku_leaf_name(leaf):
                        leaf["展示名"] = str(key).strip()
                    rows.append(leaf)
            else:
                rows = [raw]
        else:
            rows = [raw]
    else:
        return []
    skus: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        # 规格表「是否上架=否」的叶子跳过。
        on_sale = row.get("是否上架")
        if on_sale is not None and str(on_sale).strip() in {"否", "false", "False", "0"}:
            continue
        # 不能用 ``a or b``：价格/库存为 0 时会被当成缺省跳过。
        price = _first_present(row, "价格", "price", "一口价")
        qty = _first_present(
            row, "现货库存", "库存", "quantity", "数量"
        )
        outer = _first_present(
            row,
            "聚水潭_编码",
            "商家编码",
            "outer_id",
            "outerId",
            "编码",
        )
        if outer is None:
            outer = ""
        name = _sku_leaf_name(row, fallback=f"规格{idx + 1}")
        item: dict[str, Any] = {
            "name": name,
            "price": _to_number(price, default=None),
            "quantity": _to_number(qty, default=None),
            "outer_id": str(outer or "").strip(),
            "raw": row,
        }
        skus.append(item)
    return skus


def _first_present(row: dict[str, Any], *keys: str) -> Any:
    """按键顺序取第一个「键存在」的值；区分缺省与显式 0/空串。"""
    for key in keys:
        if key in row:
            return row.get(key)
    return None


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
    use_probe_defaults: bool = False,
) -> dict[str, Any]:
    """把 prepare / task_params 规范成上架映射结果。

    ``use_probe_defaults``：仅联调本色刀纸时开；注入 ``DEFAULT_PROBE_ATTRS``，
    缺规格时才允许 price=99/quantity=1。生产任务务必保持 False。

    返回字段（下游固定读这些键）::

        title / shopping_title / category_path / brand / freight_name
        attrs / skus / media{main_path, attachments} / defaults_used / raw
        capability（sku_mode / multi_sku）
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
        if use_probe_defaults:
            brand = "哇爱"
            defaults_used.append("品牌：飞书未给、探针联调默认=哇爱")
        else:
            raise PublishError("飞书缺少品牌；勿静默默认哇爱（防错品）")

    freight_name = field_text(
        task_params.get("运费模版") or task_params.get("运费模板")
    )

    attrs = _normalize_attrs(
        task_params.get("上架属性") or task_params.get("属性模版")
    )
    if use_probe_defaults:
        for name, value in DEFAULT_PROBE_ATTRS.items():
            if name not in attrs:
                attrs[name] = value
                defaults_used.append(
                    f"属性「{name}」：飞书未给、探针联调默认（仅本色刀纸）"
                )

    skus = _normalize_skus(
        task_params.get("规格模板_list")
        or task_params.get("规格模版_list")
        or task_params.get("规格模板")
    )
    if not skus:
        if use_probe_defaults:
            skus = [
                {
                    "name": "默认规格",
                    "price": 99,
                    "quantity": 1,
                    "outer_id": "",
                    "raw": {},
                }
            ]
            defaults_used.append(
                "规格：飞书未给、探针联调默认 price=99 quantity=1"
            )
        else:
            raise PublishError(
                "飞书缺少规格模板（规格模板_list）"
            )
    for sku in skus:
        if not str(sku.get("name") or "").strip():
            sku["name"] = "默认规格"
        # 价格：None/空才算缺；显式 0 保留（可能是真实零价意图），交给 form 校验。
        if sku.get("price") is None or sku.get("price") == "":
            if use_probe_defaults:
                sku["price"] = 99
                defaults_used.append("规格价格：飞书未给、探针联调默认=99")
            else:
                raise PublishError("飞书规格缺少价格（价格/price/一口价）")
        if sku.get("quantity") is None or sku.get("quantity") == "":
            if use_probe_defaults:
                sku["quantity"] = 1
                defaults_used.append("规格库存：飞书未给、探针联调默认=1")
            else:
                raise PublishError("飞书规格缺少库存（库存/quantity/数量）")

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

    # 飞书若直接给了叶子数字 ID，透传给编排层，可跳过中文路径递归。
    cat_id = ""
    for key in ("cat_id", "catId", "天猫类目ID", "类目ID", "叶子类目ID", "叶子类目id"):
        value = field_text(task_params.get(key))
        if value.isdigit():
            cat_id = value
            break

    return {
        "title": title,
        "shopping_title": shopping,
        "category_path": category_path,
        "category_path_raw": cat_raw,
        "cat_id": cat_id or None,
        "brand": brand,
        "freight_name": freight_name,
        "attrs": attrs,
        "skus": skus,
        "media": media,
        "defaults_used": defaults_used,
        "use_probe_defaults": bool(use_probe_defaults),
        "capability": {
            "sku_mode": "multi" if len(skus) > 1 else "single",
            "multi_sku": len(skus) > 1,
            "sku_count": len(skus),
            "sale_prop": "customSaleProp",
        },
        "product_name": field_text(task_params.get("销售产品")),
        "raw": task_params,
    }
