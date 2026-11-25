# -*- coding: utf-8 -*-
"""按关键词生成货品名匹配 SQL（对照影刀 812269f1 module2）。

用途
----
在 ``shangpinbiao``（或自定义表）里用多个关键词做 LIKE 打分，取最佳一条。
与抖店上架主链无关，作公共工具导出。

注意
----
生成的 SQL 把关键词嵌进字面量；已做 LIKE 转义与单引号加倍，但仍建议
只传入可信关键词，不要直接拼用户任意输入进其它动态片段。
"""

from __future__ import annotations

# math：ceil 算最少命中数。
import math

# typing：关键词序列。
from typing import Sequence


def escape_keyword(keyword: str) -> str:
    """转义 LIKE 通配符与单引号，降低注入与误匹配。"""
    return (
        str(keyword)
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
        .replace("'", "''")
    )


def generate_sql_from_keywords(
    keywords: Sequence[str],
    *,
    table: str = "shangpinbiao",
    name_column: str = "shangppin_name",
    id_column: str = "huopinid",
    barcode_column: str = "tiaomaid",
    limit: int = 1,
) -> str:
    """根据关键词列表生成完整 SELECT（含 match_count / priority 排序）。

    规则对齐影刀：关键词 <3 个需全部命中；否则至少约 65%（向上取整）。
    """
    cleaned = [str(k).strip() for k in keywords if str(k).strip()]
    if not cleaned:
        raise ValueError("关键词列表不能为空且必须为有效字符串")

    n = len(cleaned)
    min_match = n if n < 3 else math.ceil(n * 0.65)
    escaped = [escape_keyword(k) for k in cleaned]

    like_expressions = [f"{name_column} LIKE '%{k}%'" for k in escaped]
    where_condition = " OR ".join(like_expressions)
    match_count_expr = " + ".join([f"({expr})" for expr in like_expressions])

    perfect = "%" + "%".join(escaped) + "%"
    compact = "%" + "".join(escaped) + "%"
    reverse = "%" + "%".join(reversed(escaped)) + "%"

    priority_logic = (
        "CASE\n"
        f"    WHEN {name_column} LIKE '{perfect}' THEN 1\n"
        f"    WHEN {name_column} LIKE '{compact}' THEN 2\n"
        f"    WHEN {name_column} LIKE '{reverse}' THEN 3\n"
        "    ELSE 3\n"
        "END"
    )

    return f"""
SELECT {id_column},{name_column},{barcode_column}
FROM (
    SELECT {id_column},{name_column},{barcode_column},
           {match_count_expr} AS match_count,
           {priority_logic} AS priority
    FROM {table}
    WHERE {where_condition}
) AS ranked
WHERE match_count >= {min_match}
ORDER BY
    match_count DESC,
    priority ASC
LIMIT {int(limit)};
""".strip()
