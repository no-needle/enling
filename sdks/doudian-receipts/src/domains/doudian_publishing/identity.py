"""上架与复查必须使用同样的商品编号及链接，便于按原回执恢复。"""

from typing import Any  # 回执同时保存文字字段和结构化结果。

# 消费者侧商品详情页（对齐影刀 process52 / 飞书「商品链接」字段）
PRODUCT_DETAIL_URL_TMPL = (
    "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html"
    "?id={product_id}&origin_type=604"
)


def build_product_link(product_id: str | int) -> str:
    """由 product_id 拼抖音商品详情链接（飞书「商品链接」用）。"""
    return PRODUCT_DETAIL_URL_TMPL.format(product_id=str(product_id))


def attach_product_identity(report: dict[str, Any], product_id: str | int) -> None:
    """写入商品 ID / 链接（中英文字段都写，方便影刀/飞书取值）。"""
    pid = str(product_id)
    link = build_product_link(pid)
    report["product_id"] = pid
    report["product_url"] = link
    report["商品ID"] = pid
    report["商品链接"] = link
