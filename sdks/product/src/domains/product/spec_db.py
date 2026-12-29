# -*- coding: utf-8 -*-
"""上架规格 / 商品链接表读写（对照 process70 MySQL 段 + process33）。

流程位置
--------
- **循环前**：``load_spec_code_map`` 读 ``上架规格信息表``，供可选随机编号去重
- **每单成功后**：``write_one_published_to_db`` 立刻 upsert
  1. 当前商品 → ``抖音上架商品链接表``（一行）
  2. ``规格模板_list`` → ``上架规格信息表``（多行）

表名可用环境变量覆盖；凭据走当前应用的 ``.env`` 的 ``MYSQL_*``（``taskhub_db``）。
"""

from __future__ import annotations

# datetime：飞书上架时间 ms → MySQL 文本；筛近 N 天。
import datetime as _dt

# os：读表名 / 回看天数。
import os

# re：清零宽字符（对齐 process33 clean_text）。
import re

# typing：行。
from typing import Any

from taskhub_db import DbError, MysqlClient
from taskhub_feishu import FeishuApiError

from .load import DoudianFeishuLoader, FeishuLoadError, get_text


def _table_name() -> str:
    return (os.getenv("DOUDIAN_SPEC_TABLE_NAME") or "上架规格信息表").strip()


def _product_link_table() -> str:
    return (
        os.getenv("DOUDIAN_PRODUCT_LINK_TABLE_NAME") or "抖音上架商品链接表"
    ).strip()


def _lookback_days() -> int:
    raw = (os.getenv("DOUDIAN_DB_LOOKBACK_DAYS") or "3").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 3


def _clean_text(text: Any) -> str:
    """去掉零宽字符、方向控制符等不可见字符（对齐影刀 process33）。"""
    s = str(text or "")
    return re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]", "", s).strip()


def _field_text(value: Any, *, join: bool = False) -> str:
    """飞书多行文本 / 单向关联 → 纯文本。"""
    if value is None:
        return ""
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "".join(parts) if join else (parts[0] if parts else "")
    if isinstance(value, dict):
        return str(value.get("text") or value.get("link") or "")
    return str(value)


def load_spec_code_map(client: MysqlClient | None = None) -> dict[str, list[Any]]:
    """读已上架规格编号：模版名 → 编号列表。"""
    db = client or MysqlClient()
    try:
        rows = db.query(table=_table_name(), fields="*")
    except DbError:
        # 兼容影刀字段不全时只取两列
        rows = db.query(
            table=_table_name(),
            fields="规格模版名称,当前编号",
        )
    out: dict[str, list[Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = row.get("规格模版名称")
        code = row.get("当前编号")
        if not name:
            continue
        out.setdefault(str(name), [])
        if code is not None and code not in out[str(name)]:
            out[str(name)].append(code)
    return out


def collect_spec_rows_from_product(product: dict[str, Any]) -> list[dict[str, Any]]:
    """从「当前商品.规格模板_list」抽出待写入 ``上架规格信息表`` 的行。

    对齐影刀 UI 填规格时 append 的结构（无随机编号字段时不写 ``当前编号``）：
    ``规格模版名称 / 规格参数1_选择 / 规格参数2_选择 / 聚水潭_编码 / 价格 / 现货库存``。
    """
    tpl_name = str(product.get("规格模版名称") or "").strip()
    specs = product.get("规格模板_list") or {}
    if not isinstance(specs, dict) or not specs:
        return []
    rows: list[dict[str, Any]] = []
    for _key, detail in specs.items():
        if not isinstance(detail, dict):
            continue
        if str(detail.get("是否上架") or "是") in ("否", "false", "False", "0"):
            continue
        p1 = detail.get("规格参数1-选择")
        if p1 is None:
            p1 = detail.get("规格参数1_选择")
        p2 = detail.get("规格参数2-选择")
        if p2 is None:
            p2 = detail.get("规格参数2_选择")
        rows.append(
            {
                "规格模版名称": str(
                    detail.get("规格模版名称") or tpl_name or ""
                ).strip(),
                "规格参数1_选择": str(p1 or "").strip(),
                "规格参数2_选择": str(p2 or "").strip(),
                "聚水潭_编码": str(
                    get_text(detail.get("聚水潭_编码")) or ""
                ).strip(),
                "价格": detail.get("价格"),
                "现货库存": detail.get("现货库存"),
            }
        )
    return rows


def append_published_specs(
    rows: list[dict[str, Any]],
    *,
    client: MysqlClient | None = None,
    fields: str | None = None,
) -> int:
    """批量写入已上架规格行。

    表 ``上架规格信息表`` **无主键**（仅 MUL 在规格模版名称），
    ``batch_upsert`` 会失败，故用 ``batch_insert`` 追加（对齐影刀落库行为）。
    """
    if not rows:
        return 0
    db = client or MysqlClient()
    keys = list(fields.split(",")) if fields else list(rows[0].keys())
    keys = [k.strip() for k in keys if k.strip()]
    data = [[row.get(k) for k in keys] for row in rows]
    return db.batch_insert(
        table=_table_name(),
        fields=",".join(keys),
        data_list=data,
    )


def _product_link_row_from_feishu(fields: dict[str, Any]) -> dict[str, Any]:
    """飞书上架商品 fields → ``抖音上架商品链接表`` 一行（对齐 process33）。"""
    link_raw = fields.get("商品链接")
    product_link = ""
    if isinstance(link_raw, dict):
        product_link = str(link_raw.get("link") or link_raw.get("text") or "")
    elif link_raw:
        product_link = str(link_raw)

    ts = fields.get("上架时间")
    publish_time = ""
    if isinstance(ts, (int, float)) and ts > 0:
        publish_time = _dt.datetime.fromtimestamp(float(ts) / 1000.0).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    elif ts:
        publish_time = str(ts)

    return {
        "链接编号": fields.get("链接编号"),
        "销售渠道": _field_text(fields.get("销售渠道")),
        "销售产品": _field_text(fields.get("销售产品")),
        "渠道类目_可选": _field_text(fields.get("渠道类目-可选"), join=True),
        "渠道类目": _field_text(fields.get("渠道类目")),
        "销售店铺": _field_text(fields.get("销售店铺")),
        "运费模版": _field_text(fields.get("运费模版")),
        "属性模版表": _clean_text(_field_text(fields.get("属性模版表"))),
        "属性模版名称": _field_text(fields.get("属性模版名称"))
        or str(fields.get("属性模版名称") or ""),
        "规格模版": _field_text(fields.get("规格模版"))
        or _field_text(fields.get("规格模版名称"))
        or str(fields.get("规格模版名称") or ""),
        "1级类目": _field_text(fields.get("1级类目")),
        "2级类目": _field_text(fields.get("2级类目")),
        "3级类目": _field_text(fields.get("3级类目")),
        "完整类目": _field_text(fields.get("完整类目")),
        "品牌": fields.get("品牌") if not isinstance(fields.get("品牌"), list) else _field_text(fields.get("品牌")),
        "链接长标题": fields.get("链接长标题"),
        "产品短标题": fields.get("产品短标题"),
        "上架状态": fields.get("上架状态"),
        "上架时间": publish_time,
        "商品链接": product_link,
    }


def sync_recent_products_to_db(
    loader: DoudianFeishuLoader,
    *,
    client: MysqlClient | None = None,
    lookback_days: int | None = None,
) -> int:
    """近 N 天飞书「已上架」→ upsert ``抖音上架商品链接表``（process33 商品段）。"""
    days = lookback_days if lookback_days is not None else _lookback_days()
    since = (_dt.date.today() - _dt.timedelta(days=days)).strftime("%Y-%m-%d")
    # 飞书筛选公式：对齐影刀 AND(上架时间>TODATE(...), 上架状态="已上架")
    filt = (
        f'AND(CurrentValue.[上架时间]>TODATE("{since}"), '
        f'CurrentValue.[上架状态]="已上架")'
    )
    try:
        records = loader.client.list_records(
            loader.app_token,
            loader.product_table,
            filter=filt,
        )
    except FeishuApiError as exc:
        raise FeishuLoadError(f"筛近已上架商品失败: {exc}") from exc

    rows: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        fields = rec.get("fields") if isinstance(rec.get("fields"), dict) else rec
        if not isinstance(fields, dict):
            continue
        rows.append(_product_link_row_from_feishu(fields))
    if not rows:
        return 0

    keys = [
        "链接编号",
        "销售渠道",
        "销售产品",
        "渠道类目_可选",
        "渠道类目",
        "销售店铺",
        "运费模版",
        "属性模版表",
        "属性模版名称",
        "规格模版",
        "1级类目",
        "2级类目",
        "3级类目",
        "完整类目",
        "品牌",
        "链接长标题",
        "产品短标题",
        "上架状态",
        "上架时间",
        "商品链接",
    ]
    data = [[row.get(k) for k in keys] for row in rows]
    db = client or MysqlClient()
    return db.batch_upsert(
        table=_product_link_table(),
        fields=",".join(keys),
        data_list=data,
        index_fields="链接编号",
    )


_PRODUCT_LINK_KEYS = [
    "链接编号",
    "销售渠道",
    "销售产品",
    "渠道类目_可选",
    "渠道类目",
    "销售店铺",
    "运费模版",
    "属性模版表",
    "属性模版名称",
    "规格模版",
    "1级类目",
    "2级类目",
    "3级类目",
    "完整类目",
    "品牌",
    "链接长标题",
    "产品短标题",
    "上架状态",
    "上架时间",
    "商品链接",
]


def product_link_row_from_product(
    product: dict[str, Any],
    *,
    product_link: str = "",
    publish_time: str | None = None,
    status: str = "已上架",
) -> dict[str, Any]:
    """当前商品 dict + 上架结果 → ``抖音上架商品链接表`` 一行。"""
    full = str(product.get("完整类目") or "").strip()
    cats = [p.strip() for p in full.replace("／", ">").split(">") if p.strip()]
    attr_tpl = product.get("属性模版表")
    now = publish_time or _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return {
        "链接编号": product.get("链接编号"),
        "销售渠道": _field_text(product.get("销售渠道"))
        or str(product.get("销售渠道") or ""),
        "销售产品": _field_text(product.get("销售产品"))
        or str(product.get("销售产品") or ""),
        "渠道类目_可选": _field_text(product.get("渠道类目-可选"), join=True)
        or str(product.get("渠道类目-可选") or ""),
        "渠道类目": _field_text(product.get("渠道类目"))
        or str(product.get("渠道类目") or ""),
        "销售店铺": _field_text(product.get("销售店铺"))
        or str(product.get("销售店铺") or product.get("shop") or ""),
        "运费模版": _field_text(product.get("运费模版"))
        or str(product.get("运费模版") or ""),
        "属性模版表": _clean_text(_field_text(attr_tpl)),
        "属性模版名称": str(product.get("属性模版名称") or ""),
        "规格模版": str(product.get("规格模版名称") or ""),
        "1级类目": cats[0] if len(cats) > 0 else "",
        "2级类目": cats[1] if len(cats) > 1 else "",
        "3级类目": cats[2] if len(cats) > 2 else "",
        "完整类目": full,
        "品牌": product.get("品牌")
        if not isinstance(product.get("品牌"), list)
        else _field_text(product.get("品牌")),
        "链接长标题": product.get("链接长标题"),
        "产品短标题": product.get("产品短标题"),
        "上架状态": status,
        "上架时间": now,
        "商品链接": str(product_link or ""),
    }


def upsert_product_link_row(
    row: dict[str, Any],
    *,
    client: MysqlClient | None = None,
) -> int:
    """单行 upsert 到 ``抖音上架商品链接表``（主键/唯一键：链接编号）。"""
    db = client or MysqlClient()
    data = [[row.get(k) for k in _PRODUCT_LINK_KEYS]]
    return db.batch_upsert(
        table=_product_link_table(),
        fields=",".join(_PRODUCT_LINK_KEYS),
        data_list=data,
        index_fields="链接编号",
    )


def write_one_published_to_db(
    product: dict[str, Any],
    *,
    product_link: str = "",
    publish_time: str | None = None,
    client: MysqlClient | None = None,
) -> dict[str, int]:
    """上架成功后立刻写库：商品链接表 1 行 + 规格表 N 行。

    :return: ``{"products": n, "specs": m}``
    """
    db = client or MysqlClient()
    link_row = product_link_row_from_product(
        product,
        product_link=product_link,
        publish_time=publish_time,
        status="已上架",
    )
    products_n = upsert_product_link_row(link_row, client=db)
    spec_rows = collect_spec_rows_from_product(product)
    specs_n = append_published_specs(spec_rows, client=db) if spec_rows else 0
    return {"products": products_n, "specs": specs_n}


def write_publish_db_after_loop(
    loader: DoudianFeishuLoader,
    spec_rows: list[dict[str, Any]] | None = None,
    *,
    client: MysqlClient | None = None,
    sync_products: bool = True,
) -> dict[str, int]:
    """兼容旧批量写库（近 N 天飞书已上架 + 规格列表）。主路径已改为每单 ``write_one_published_to_db``。"""
    db = client or MysqlClient()
    out = {"products": 0, "specs": 0}
    if sync_products:
        out["products"] = sync_recent_products_to_db(loader, client=db)
    if spec_rows:
        out["specs"] = append_published_specs(spec_rows, client=db)
    return out
