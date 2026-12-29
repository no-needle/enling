"""飞书列表入口只读已配置的表。默认只返回记录编号，明确允许的业务字段才进入子任务。"""

import os  # 从 Worker 环境读取表标识，避免将应用凭据放进调度参数。

from domains.product.settings import product_settings
from taskhub_feishu.bitable import BitableClient


def run(payload):
    token = os.getenv("FEISHU_QUERY_APP_TOKEN")
    table = os.getenv("FEISHU_QUERY_TABLE_ID")
    if payload.get("product_scope") is not None:
        # 普通飞书列表保持原来的查询表；批量上架与商品准备使用同一商品配置。
        product = product_settings(query=True)
        token, table = product["APP_TOKEN"], product["PRODUCT_TABLE"]
    if not token or not table:
        raise ValueError("请配置 FEISHU_QUERY_APP_TOKEN 和 FEISHU_QUERY_TABLE_ID")
    allowed = {k.strip() for k in os.getenv("FEISHU_QUERY_FIELDS", "").split(",") if k.strip()}
    client = BitableClient(app_id=os.environ["FEISHU_APP_ID"], app_secret=os.environ["FEISHU_APP_SECRET"])
    # 每页大小只影响请求次数，查询完整后再按业务键拆分。
    rows = client.list_records(token, table, filter=payload.get("filter") or None, page_size=500, max_pages=None)
    scope = payload.get("product_scope")
    if scope is not None:
        # 筛选表达式由操作员填写，必须逐条复核实际归属。批量派发只交付编号，避免泄漏整行。
        channel, shop = scope["channel"], scope["shop"]
        for row in rows:
            fields = row.get("fields") or {}
            if (fields.get("销售渠道") != channel or fields.get("销售店铺") not in (shop, f"{shop}_{channel}")
                    or fields.get("上架状态") != "待上架"):
                raise ValueError("存在非待上架商品或渠道、店铺不匹配，请检查查询条件")
        return {"ok": True, "product_scope": scope, "total": len(rows),
                "items": [{"record_id": row["record_id"]} for row in rows]}
    items = [{"record_id": row["record_id"],
              "fields": {k: v for k, v in row.get("fields", {}).items() if k in allowed}} for row in rows]
    return {"ok": True, "items": items, "total": len(items)}
