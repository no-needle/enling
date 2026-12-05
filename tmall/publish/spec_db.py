# -*- coding: utf-8 -*-
"""天猫上架 MySQL 写库（对齐影刀 process33「D1上架商品写入数据库」）。

公共能力复用（禁止平行造轮子）
------------------------------
- 连接 / CRUD：``common.db.MysqlClient``（根 ``.env`` 的 ``MYSQL_*``）
- 业务读写：直接复用 ``doudian.publish.feishu.spec_db``

影刀天猫 RPA 证据
----------------
``process33`` 批量 upsert 的表名就是：

1. ``抖音上架商品链接表``（商品一行，按「链接编号」）
2. ``上架规格信息表``（规格多行）

与抖店 Python 客户端落库目标一致，故**不**再写一套 SQL / 行映射。
本模块只做：说明入口、规格结构兼容、可选环境表名覆盖。

流程位置（对齐抖店 ``auto.write_one_published_to_db``）
----------------------------------------------------
正式上架成功且拿到 ``itemId`` 后立刻写库；失败不阻断上架结论（记 warn）。
"""

from __future__ import annotations

# os：可选 TMALL_* 表名覆盖；临时对齐抖店 env 键。
import os

# typing：行 / 返回。
from typing import Any

# 讲解：底层 CRUD 已在 common.db；业务 upsert/insert 已在抖店 spec_db。
from common.db import DbError, MysqlClient
from doudian.publish.feishu.spec_db import (
    append_published_specs,
    collect_spec_rows_from_product as _doudian_collect_spec_rows,
    load_spec_code_map,
    product_link_row_from_product,
    upsert_product_link_row,
)

__all__ = [
    "DbError",
    "MysqlClient",
    "append_published_specs",
    "collect_spec_rows_from_product",
    "load_spec_code_map",
    "product_link_row_from_product",
    "upsert_product_link_row",
    "write_one_published_to_db",
]


def _apply_tmall_table_env() -> dict[str, str | None]:
    """若配置了 ``TMALL_*`` 表名，临时映射到抖店 spec_db 读取的 ``DOUDIAN_*``。

    默认不设：与影刀一致，仍写「抖音上架商品链接表」+「上架规格信息表」。
    返回旧值便于还原，避免污染同进程其它抖店任务。
    """
    keys = (
        ("TMALL_SPEC_TABLE_NAME", "DOUDIAN_SPEC_TABLE_NAME"),
        ("TMALL_PRODUCT_LINK_TABLE_NAME", "DOUDIAN_PRODUCT_LINK_TABLE_NAME"),
        ("TMALL_DB_LOOKBACK_DAYS", "DOUDIAN_DB_LOOKBACK_DAYS"),
    )
    previous: dict[str, str | None] = {}
    for tmall_key, doudian_key in keys:
        value = (os.getenv(tmall_key) or "").strip()
        if not value:
            continue
        previous[doudian_key] = os.environ.get(doudian_key)
        os.environ[doudian_key] = value
    return previous


def _restore_env(previous: dict[str, str | None]) -> None:
    for key, old in previous.items():
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


def _as_spec_dict(product: dict[str, Any]) -> dict[str, Any]:
    """保证 ``规格模板_list`` 为抖店 collect 期望的「展示名 → 叶子 dict」。

    天猫映射层有时会把叶子收成 list；写库前还原，避免漏写规格行。
    """
    out = dict(product)
    raw = out.get("规格模板_list")
    if isinstance(raw, dict) and raw:
        return out
    if not isinstance(raw, list) or not raw:
        return out
    rebuilt: dict[str, Any] = {}
    for idx, row in enumerate(raw):
        if not isinstance(row, dict):
            continue
        name = (
            str(row.get("规格明细名称") or row.get("展示名") or "").strip()
            or str(row.get("规格参数1-选择") or row.get("规格参数1_选择") or "").strip()
            or f"sku_{idx + 1}"
        )
        rebuilt[name] = row
    if rebuilt:
        out["规格模板_list"] = rebuilt
    return out


def collect_spec_rows_from_product(product: dict[str, Any]) -> list[dict[str, Any]]:
    """从当前商品抽出待写入 ``上架规格信息表`` 的行（兼容 list/dict 规格）。"""
    return _doudian_collect_spec_rows(_as_spec_dict(product))


def write_one_published_to_db(
    product: dict[str, Any],
    *,
    product_link: str = "",
    publish_time: str | None = None,
    client: MysqlClient | None = None,
) -> dict[str, int]:
    """上架成功后立刻写库：商品链接表 1 行 + 规格表 N 行。

    对齐影刀 process33 + 抖店 ``write_one_published_to_db``。
    :return: ``{"products": n, "specs": m}``
    """
    previous = _apply_tmall_table_env()
    try:
        db = client or MysqlClient()
        normalized = _as_spec_dict(product)
        link_row = product_link_row_from_product(
            normalized,
            product_link=product_link,
            publish_time=publish_time,
            status="已上架",
        )
        products_n = upsert_product_link_row(link_row, client=db)
        spec_rows = collect_spec_rows_from_product(normalized)
        specs_n = append_published_specs(spec_rows, client=db) if spec_rows else 0
        return {"products": products_n, "specs": specs_n}
    finally:
        _restore_env(previous)
