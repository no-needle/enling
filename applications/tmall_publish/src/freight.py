"""天猫上架模块。按模板名称或编号解析运费，防止匹配错误的模板。"""

from __future__ import annotations

from typing import Any  # 标注来自平台的动态字段。
from .base import (
    AutoPublishError,
    logger,
)
from .images import (
    _schema_components,
)


def _normalize_freight_name(name: str) -> str:
    """运费模板名归一：去空白、统一全半角括号，便于飞书名与平台选项对齐。"""
    text = str(name or "").strip().casefold()
    for src, dst in (
        ("【", "["),
        ("】", "]"),
        ("（", "("),
        ("）", ")"),
        (" ", ""),
        ("\u3000", ""),
    ):
        text = text.replace(src, dst)
    return text


def _iter_freight_template_options(node: Any) -> list[tuple[str, str]]:
    """从 schema 节点递归收集 ``(名称, 数字ID)`` 运费模板选项。"""
    options: list[tuple[str, str]] = []
    pending: list[Any] = [node]
    while pending:
        cur = pending.pop()
        if isinstance(cur, dict):
            label = str(
                cur.get("text") or cur.get("label") or cur.get("name") or ""
            ).strip()
            value = str(cur.get("value") or cur.get("id") or "").strip()
            # 运费模板 ID 通常很长；排除「邮寄/买家承担」这类短枚举。
            if label and value.isdecimal() and len(value) >= 6:
                options.append((label, value))
            pending.extend(cur.values())
        elif isinstance(cur, list):
            pending.extend(cur)
    return options


def _freight_option_roots(schema) -> list[Any]:
    """运费选项真实挂在 components.tmExtractWay，models 里经常没有。"""
    roots: list[Any] = []
    models = schema.get("models") if isinstance(schema, dict) else None
    if isinstance(models, dict) and models.get("tmExtractWay") is not None:
        roots.append(models.get("tmExtractWay"))
    components = _schema_components(schema)
    if components.get("tmExtractWay") is not None:
        roots.append(components.get("tmExtractWay"))
    return roots


def _match_freight_template_id(
    options: list[tuple[str, str]], template_name: str
) -> str | None:
    """先精确匹配名称，再归一化匹配；必须唯一。"""
    wanted = str(template_name or "").strip()
    if not wanted:
        return None
    exact = {value for label, value in options if label == wanted}
    if len(exact) == 1:
        return exact.pop()
    if len(exact) > 1:
        raise AutoPublishError(
            f"运费模板名称「{wanted}」对应多个 ID（{', '.join(sorted(exact))}），"
            "请提供 freight_template_id"
        )
    norm = _normalize_freight_name(wanted)
    soft = {
        value
        for label, value in options
        if _normalize_freight_name(label) == norm
    }
    if len(soft) == 1:
        return soft.pop()
    if len(soft) > 1:
        raise AutoPublishError(
            f"运费模板名称「{wanted}」归一化后对应多个 ID，请提供 freight_template_id"
        )
    return None


def _fetch_freight_templates_via_api(client, schema) -> list[tuple[str, str]]:
    """SSR 选项不全时，调 ``refreshDeliveryTemplates`` 拉店铺运费模板列表。"""
    if client is None:
        return []
    g = schema.get("global") or {}
    cat_id = str(g.get("catId") or schema.get("cat_id") or "").strip()
    item_id = str(g.get("id") or g.get("itemId") or "").strip()
    publish_url = str(schema.get("publish_url") or "").strip()
    referer = publish_url or (
        f"https://sell.publish.tmall.com/tmall/publish.htm?catId={cat_id}"
        if cat_id
        else "https://sell.publish.tmall.com/tmall/publish.htm"
    )
    try:
        resp = client.post(
            "/tmall/asyncOpt.htm?optType=refreshDeliveryTemplates",
            data={
                "catId": cat_id,
                "itemId": item_id,
                "jsonBody": "{}",
            },
            headers={
                "Referer": referer,
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        body = resp.json()
    except Exception as exc:  # noqa: BLE001 — 网络/解析失败交回名称匹配错误
        logger.warning("步骤:刷新运费模板列表失败 tip=%s", str(exc)[:160])
        return []
    data = body.get("data") if isinstance(body, dict) else None
    source = None
    if isinstance(data, dict):
        source = data.get("dataSource")
    if not isinstance(source, list):
        return []
    return _iter_freight_template_options(source)


def _apply_publish_freight(form, schema, *, template_name, template_id, client=None):
    """按名称匹配运费模板 ID，避免静默沿用别店默认模板。

    选项优先读 ``components.tmExtractWay``（publish.htm SSR）；找不到再调
    ``refreshDeliveryTemplates``。也可直接传 ``freight_template_id``。
    """
    extract = (schema.get("form_values") or {}).get("tmExtractWay")
    name = str(template_name or "").strip()
    tid = str(template_id or "").strip()
    if name and not tid:
        options: list[tuple[str, str]] = []
        for root in _freight_option_roots(schema):
            options.extend(_iter_freight_template_options(root))
        # 去重保序，避免同一条在 models/components 重复出现。
        dedup: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for row in options:
            if row in seen:
                continue
            seen.add(row)
            dedup.append(row)
        tid = _match_freight_template_id(dedup, name) or ""
        if not tid:
            remote = _fetch_freight_templates_via_api(client, schema)
            for row in remote:
                if row not in seen:
                    seen.add(row)
                    dedup.append(row)
            tid = _match_freight_template_id(dedup, name) or ""
        if not tid:
            sample = "、".join(label for label, _value in dedup[:8]) or "（无选项）"
            raise AutoPublishError(
                f"发布表单中无法唯一匹配运费模板「{name}」；"
                f"当前可选：{sample}。请核对名称或提供 freight_template_id"
            )
    if not tid:
        if isinstance(extract, dict):
            form["tmExtractWay"] = extract
        else:
            form.pop("tmExtractWay", None)
        return
    if not tid.isdecimal():
        raise AutoPublishError("freight_template_id 必须为数字 ID")
    # 保留 schema 的物流结构，只替换买家运费模板的 value。
    way = dict(extract) if isinstance(extract, dict) else {"value": ["2"], "etc": None}
    logistics = dict(way.get("logistics") or {"value": "1"})
    buyer = dict(logistics.get("buyer") or {"value": "1"})
    template = dict(buyer.get("template") or {})
    buyer["template"] = {**template, "value": tid}
    logistics["buyer"] = buyer
    form["tmExtractWay"] = {**way, "logistics": logistics}
