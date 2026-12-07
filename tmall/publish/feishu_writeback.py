# -*- coding: utf-8 -*-
"""天猫上架结果回写飞书商品表。

设计取舍
--------
- **复用**抖店 ``DoudianFeishuLoader.update_publish_status``，不改 ``common/``。
- 表定位：``TMALL_FEISHU_*``，规格表无关；缺 token 时回落 ``DOUDIAN_FEISHU_*``
  （与 prepare 同一商品表时）。
- 回写失败只返回 warning，**不改**上架结论（对齐拼多多）。

相关知识点
----------
- 飞书多维表日期字段要毫秒时间戳
- 「商品链接」为 url 对象 ``{text, link}``
"""

from __future__ import annotations

# os：读 TMALL_FEISHU_* / DOUDIAN_FEISHU_*。
import os

# time：上架时间毫秒戳。
import time

# typing：结果结构。
from typing import Any

# load_envs：拉 tmall + doudian 分层配置。
from common.envload import load_envs

# 讲解：复用抖店 loader 的回写 API，避免再写一套 bitable update。
from doudian.publish.feishu.load import (
    DoudianFeishuLoader,
    FeishuLoadError,
    build_bitable_client,
)

__all__ = [
    "build_tmall_feishu_loader",
    "item_detail_url",
    "write_publish_result",
]


def item_detail_url(item_id: str | int | None) -> str | None:
    """天猫详情页；无 id 返回 None。"""
    text = str(item_id or "").strip()
    if not text:
        return None
    return f"https://detail.tmall.com/item.htm?id={text}"


def build_tmall_feishu_loader() -> DoudianFeishuLoader:
    """构造指向天猫商品表的 loader（回写只需 app_token + product_table）。"""
    load_envs("tmall")
    load_envs("doudian")
    app_token = (
        os.getenv("TMALL_FEISHU_APP_TOKEN") or os.getenv("DOUDIAN_FEISHU_APP_TOKEN") or ""
    ).strip()
    product_table = (
        os.getenv("TMALL_FEISHU_PRODUCT_TABLE")
        or os.getenv("DOUDIAN_FEISHU_PRODUCT_TABLE")
        or ""
    ).strip()
    if not app_token or not product_table:
        raise FeishuLoadError("缺少天猫飞书商品表配置，无法回写")
    return DoudianFeishuLoader(
        client=build_bitable_client(
            app_id=os.getenv("FEISHU_APP_ID"),
            app_secret=os.getenv("FEISHU_APP_SECRET"),
        ),
        app_token=app_token,
        product_table=product_table,
        # 回写不读规格表；占位避免 loader 校验空串（若有）。
        spec_table=os.getenv("TMALL_FEISHU_SPEC_TABLE")
        or os.getenv("DOUDIAN_FEISHU_SPEC_TABLE")
        or product_table,
    )


def write_publish_result(
    record_id: str,
    *,
    ok: bool,
    item_id: str | None = None,
    submit_mode: str = "formal",
    error: str | None = None,
    remark_extra: str = "",
    loader: DoudianFeishuLoader | None = None,
) -> dict[str, Any]:
    """把上架结果回写飞书。

    上架状态只有「已上架」和「数据异常」。正式提交成功且有商品 ID 才写已上架。
    仓库草稿成功也写数据异常，备注里说明已保存草稿、未正式上架。
    """
    from common.taskhub.lease import ensure_lease

    ensure_lease()
    rid = str(record_id or "").strip()
    if not rid:
        return {"ok": False, "warning": "无 record_id，跳过回写"}

    if ok and submit_mode == "formal" and str(item_id or "").strip():
        status = "已上架"
    else:
        status = "数据异常"

    parts = [
        f"mode={submit_mode}",
        f"itemId={item_id or '-'}",
    ]
    if ok and submit_mode != "formal":
        parts.append("已保存草稿，未正式上架")
    if remark_extra:
        parts.append(str(remark_extra)[:120])
    if error:
        parts.append(f"错误={error}"[:200])
    remark = " ".join(parts)[:190]
    link = item_detail_url(item_id) if ok else None
    publish_ms = int(time.time() * 1000) if status == "已上架" else None

    last_warning = ""
    for _ in range(3):
        try:
            lb = loader or build_tmall_feishu_loader()
            lb.update_publish_status(
                rid,
                status=status,
                product_id=str(item_id) if item_id else None,
                product_link=link,
                remark=remark,
                publish_time_ms=publish_ms,
            )
            return {
                "ok": True,
                "status": status,
                "fields": ["上架状态", "商品ID", "商品链接", "备注", "上架时间"],
                "record_id": rid,
            }
        except Exception as exc:  # noqa: BLE001 — 回写失败不抛穿
            last_warning = str(exc)
    return {"ok": False, "warning": f"回写失败（不影响上架）: {last_warning}"}
