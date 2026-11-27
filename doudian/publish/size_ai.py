# -*- coding: utf-8 -*-
"""尺码表 AI 图析（仅有尺码图时调抖店 asyncRefetch）。

动机
----
部分类目 ``size_info_template_id`` 必填。飞书侧往往只有尺码图，没有结构化
尺码表。发布页上传尺码图后会调：

``POST /product/tproduct/asyncRefetchSchema?action=size_info_template_id_upload_refresh``

并把 CDN 地址放进 ``context.feature.size_info_template_img``；响应给
``async_options``，再轮询 ``getAsyncRefetchSchema`` 直到 ``status=success``，
回填 ``model.size_info`` / ``size_info_template_id`` 等。

知识点
------
- 与 ``getSchema`` 一样需要当次 ``msToken`` / ``a_bogus``（或浏览器现签）
- 前端：有 ``async_options.url`` 就按 ``interval`` 轮询，直到
  ``status`` ∈ success/failed/terminated；成功则 ``Object.keys(model)`` 写回表单
- 本包约定素材目录名：``尺码图`` / ``尺码表`` / ``size_chart``；或商品字段
  ``尺码图_路径`` / ``size_info_template_img``（已是 CDN）
"""

from __future__ import annotations

# re：从 async_options.url 抽 query。
import re

# time：轮询间隔 sleep。
import time

# parse_qs / urlparse：拆 task_id / action。
from urllib.parse import parse_qs, urlparse

# Path：本地尺码图。
from pathlib import Path

# typing：schema model / context。
from typing import Any

from .feishu.product import list_images
from .product import ProductApiError, ProductPublisher, wrap_schema_field

# 素材根下可能的尺码图目录名（按优先级）
SIZE_IMAGE_FOLDERS: tuple[str, ...] = (
    "尺码图",
    "尺码表",
    "size_chart",
    "size",
)

# 商品字典里可直接给的本地路径 / CDN
SIZE_IMAGE_PATH_KEYS: tuple[str, ...] = (
    "尺码图_路径",
    "尺码表_路径",
    "size_chart_path",
    "size_info_image_path",
)
SIZE_IMAGE_URL_KEYS: tuple[str, ...] = (
    "size_info_template_img",
    "尺码图_url",
    "尺码图URL",
    "size_chart_url",
)

SIZE_AI_ACTION = "size_info_template_id_upload_refresh"


def resolve_size_image_paths(
    product: dict[str, Any],
    asset_dir: str | Path | None = None,
) -> list[Path]:
    """收集本地尺码图：显式路径优先，否则扫素材根下约定目录。"""
    out: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        rp = p.resolve()
        if rp in seen or not p.is_file():
            return
        seen.add(rp)
        out.append(p)

    for key in SIZE_IMAGE_PATH_KEYS:
        raw = product.get(key)
        if raw:
            _add(Path(str(raw)))

    root = Path(str(asset_dir)) if asset_dir else None
    if root and root.is_dir():
        folders = dict(product.get("folders") or {})
        names = [folders["size"]] if folders.get("size") else list(SIZE_IMAGE_FOLDERS)
        for name in names:
            folder = root / str(name)
            for img in list_images(folder):
                _add(img)
                # AI 接口一次一张；先取目录里排序后的第一张即可
                if out:
                    return out[:1]
    return out[:1]


def resolve_size_image_url(product: dict[str, Any]) -> str | None:
    """若商品已带尺码图 CDN，直接返回（跳过再上传）。"""
    for key in SIZE_IMAGE_URL_KEYS:
        url = str(product.get(key) or "").strip()
        if url.startswith("http"):
            return url
    return None


def size_info_already_filled(product: dict[str, Any]) -> bool:
    """是否已有可用尺码模板 / 结构化尺码表（不必再走 AI）。"""
    tid = (
        product.get("size_info_template_id")
        or product.get("尺码模板ID")
        or product.get("尺码模版ID")
    )
    if tid not in (None, "", 0, "0"):
        return True
    si = product.get("size_info")
    if isinstance(si, dict):
        table = si.get("size_table") if isinstance(si.get("size_table"), dict) else si
        if isinstance(table, dict) and table.get("config_table"):
            return True
    return False


def needs_size_info_ai(
    product: dict[str, Any],
    *,
    size_image_url: str | None = None,
    size_image_paths: list[Path] | None = None,
) -> bool:
    """仅有尺码图、没有结构化尺码字段 → 需要调 AI 图析。"""
    if size_info_already_filled(product):
        return False
    if size_image_url or resolve_size_image_url(product):
        return True
    if size_image_paths:
        return True
    return False


def parse_async_options_url(url: str) -> dict[str, str]:
    """从 ``async_options.url`` 抽出 path + query（action / task_id）。"""
    raw = str(url or "").strip()
    if not raw:
        return {}
    # 可能是相对路径 ``/product/...?a=1&b=2``
    if raw.startswith("/"):
        raw = "https://fxg.jinritemai.com" + raw
    parsed = urlparse(raw)
    qs = {k: (v[0] if v else "") for k, v in parse_qs(parsed.query).items()}
    path = parsed.path or "/product/tproduct/getAsyncRefetchSchema"
    return {"path": path, **qs}


def schema_field_value(node: Any) -> Any:
    """schema 节点（含 actions/id）或 ``{value}`` → 裸 value。"""
    if isinstance(node, dict) and "value" in node:
        return node["value"]
    return node


def extract_size_fields_from_refetch(body: dict[str, Any]) -> dict[str, Any]:
    """从 async / getAsync 成功体抽出可写入提交 model 的尺码相关字段。

    返回已是 ``{field: {value: ...}}`` 形态，可直接 ``model.update``。
    """
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    if not isinstance(data, dict):
        return {}
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    # 偶发：尺码字段挂在 data 顶层
    src = model or data
    keys = (
        "size_info_template_id",
        "size_info",
        "size_chart_form",
        "size_chart_target_value",
        "correct_size_suggestion",
        "show_difference_tips",
    )
    out: dict[str, Any] = {}
    for key in keys:
        if key not in src:
            continue
        out[key] = wrap_schema_field(schema_field_value(src[key]))
    return out


def merge_size_fields_into_model(
    model: dict[str, Any],
    size_fields: dict[str, Any],
) -> dict[str, Any]:
    """把 AI 回填字段合并进 addWithSchema model（原地改并返回）。"""
    for key, field in size_fields.items():
        model[key] = field
    return model


def analyze_size_info_from_image(
    pub: ProductPublisher,
    *,
    image_url: str,
    context: dict[str, Any],
    model: dict[str, Any],
    poll: bool = True,
    default_interval_ms: int = 2000,
    default_timeout_ms: int = 40000,
    trigger: Any = None,
    trigger_type: str = "manual",
) -> dict[str, Any]:
    """尺码图 AI 分析：asyncRefetch + 可选轮询；返回最后一次业务 JSON。

    :param image_url: batchupload 后的 CDN（写入 feature.size_info_template_img）
    :param context: 通常来自 getSchema 的 context（会浅拷贝并改 feature）
    :param model: 当前表单 model（``{field:{value}}``）
    """
    url = str(image_url or "").strip()
    if not url:
        raise ValueError("image_url 不能为空")
    if not isinstance(context, dict):
        raise ValueError("context 必须是 dict")
    if not isinstance(model, dict):
        raise ValueError("model 必须是 dict")

    ctx = dict(context)
    feature = dict(ctx.get("feature") or {})
    feature["size_info_template_img"] = url
    # 对齐抓包：有图析时这些标记常已存在；缺了补默认，避免后端判空
    feature.setdefault("not_first_render", "1")
    ctx["feature"] = feature

    start = pub.async_refetch_schema(
        action=SIZE_AI_ACTION,
        context=ctx,
        model=model,
        trigger=[] if trigger is None else trigger,
        trigger_type=trigger_type,
    )
    if not poll:
        return start
    return pub.poll_async_refetch_until_done(
        start,
        context=ctx,
        model=model,
        default_interval_ms=default_interval_ms,
        default_timeout_ms=default_timeout_ms,
    )


def ensure_size_fields_or_raise(size_fields: dict[str, Any]) -> dict[str, Any]:
    """AI 成功但没给出模板 ID / size_info 时抛错，方便流水线记 block。"""
    tid = schema_field_value(size_fields.get("size_info_template_id"))
    si = schema_field_value(size_fields.get("size_info"))
    has_table = False
    if isinstance(si, dict):
        table = si.get("size_table") if isinstance(si.get("size_table"), dict) else si
        has_table = bool(isinstance(table, dict) and table.get("config_table"))
    if tid not in (None, "", 0, "0") or has_table:
        return size_fields
    raise ProductApiError(
        "尺码 AI 图析成功但未返回 size_info_template_id / size_info.config_table",
        body={"size_fields": size_fields},
        path="/product/tproduct/getAsyncRefetchSchema",
    )


# 供单测 / 调试：从 URL 文本抽 task_id
_TASK_ID_RE = re.compile(r"[?&]task_id=([^&]+)")


def task_id_from_async_url(url: str) -> str | None:
    m = _TASK_ID_RE.search(str(url or ""))
    return m.group(1) if m else None


def sleep_ms(ms: int) -> None:
    """轮询休眠；单测可 patch。"""
    time.sleep(max(0.05, ms / 1000.0))
