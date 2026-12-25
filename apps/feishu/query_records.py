"""飞书列表入口只读已配置的表。默认只返回记录编号，明确允许的业务字段才进入子任务。"""

import os  # 从 Worker 环境读取表标识，避免将应用凭据放进调度参数。

from apps.registry import register
from common.envload import load_envs
from common.feishu.bitable import BitableClient


def _query(payload):
    load_envs("apps/feishu")
    token = os.getenv("FEISHU_QUERY_APP_TOKEN")
    table = os.getenv("FEISHU_QUERY_TABLE_ID")
    if not token or not table:
        raise ValueError("请配置 FEISHU_QUERY_APP_TOKEN 和 FEISHU_QUERY_TABLE_ID")
    allowed = {k.strip() for k in os.getenv("FEISHU_QUERY_FIELDS", "").split(",") if k.strip()}
    client = BitableClient(app_id=os.environ["FEISHU_APP_ID"], app_secret=os.environ["FEISHU_APP_SECRET"])
    # 每页大小只影响请求次数，查询完整后再按业务键拆分。
    rows = client.list_records(token, table, filter=payload.get("filter") or None, page_size=500, max_pages=None)
    items = [{"record_id": row["record_id"],
              "fields": {k: v for k, v in row.get("fields", {}).items() if k in allowed}} for row in rows]
    return {"ok": True, "items": items, "total": len(items)}


register("feishu_query_records", _query)
