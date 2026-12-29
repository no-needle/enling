"""天猫上架模块。核对必填属性、会话缓存和草稿回写。"""

from __future__ import annotations

from hashlib import sha256  # 将店铺名映射为固定长度路径。
from .base import (
    AutoPublishError,
    logger,
)


def _check_required_publish_attrs(schema, form):
    """仅检查发布表单明确标为必填的属性，避免等到提交才报告漏填。"""
    missing = []
    for block in ("keyProp", "bindProp", "itemProp"):
        values = form.get(block) or {}
        for field in schema.get(block) or []:
            if not field.get("required") or not field.get("id"):
                continue
            value = values.get(field["id"])
            # 枚举控件的外层对象可以存在，但没有选项 value 时仍未填写。
            if isinstance(value, dict) and "value" in value:
                value = value["value"]
            if isinstance(value, str):
                value = value.strip()
            if value in (None, "", [], {}):
                missing.append(field.get("label") or field["id"])
    if missing:
        raise AutoPublishError("发布表单缺少必填属性：" + "、".join(missing))


def _shop_session_path(shop):
    """按店铺隔离 Session，沿用仓库忽略规则，文件只在本地保存。"""
    from tmall.client import DEFAULT_SESSION_PATH

    key = sha256(shop.encode("utf-8")).hexdigest()
    return DEFAULT_SESSION_PATH.with_name(f"{key}.tmall_session.json")


def _try_cached_publish_client(session_path):
    """已核验店铺归属的缓存仍需在线探活，过期时交回浏览器登录。"""
    from requests import RequestException  # 连接或 HTTP 请求失败时回退到正常登录流程。
    from tmall.client import TmallClient
    from tmall.publish import PublishError
    from tmall.publish.category import list_category_children

    if not session_path.is_file():
        return None
    client = TmallClient()
    try:
        client.load_session(session_path)
        list_category_children(client)
    except (OSError, ValueError, KeyError, TypeError, RequestException, PublishError) as exc:
        logger.info("步骤:本地店铺 Session 未通过探活，重新获取会话 type=%s", type(exc).__name__)
        return None
    return client


def _write_warehouse_draft_note(record_id, item_id):
    """草稿没有公开商品链接，只更新飞书备注，保留原有上架字段。"""
    from taskhub_gateway.lease import ensure_lease
    from applications.tmall_publish.src.feishu_writeback import build_tmall_feishu_loader

    remark = "天猫仓库草稿已保存，未正式上架"
    if item_id:
        remark += f"（草稿 ID：{item_id}）"
    for _ in range(3):
        # 每次写入前确认任务仍有效，取消后的任务不能继续覆盖备注。
        ensure_lease()
        try:
            loader = build_tmall_feishu_loader()
            loader.client.update_record(
                loader.app_token, loader.product_table, record_id, {"备注": remark},
            )
            return {"ok": True, "status": "仓库草稿", "fields": ["备注"], "record_id": record_id}
        except Exception as exc:
            warning = str(exc)
    return {"ok": False, "warning": f"草稿备注回写失败: {warning}"}
