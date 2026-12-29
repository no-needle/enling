"""核对快手发样交付期限，只更新已匹配的订单。"""

from collections import defaultdict  # 按达人和商品分组后比较发布时间。
from domains.kwai_sync.fields import text as _text


DELIVERY_DAYS = 30


def _deliveries(rows, records):
    # 影刀 process3 的字典会覆盖同键视频。保留所有候选，并按实际发布时间校验履约。
    by_pair = defaultdict(list)
    for row in rows:
        by_pair[row["达人ID"], row["商品ID"]].append(row)
    updates = []
    for record in records:
        f = record["fields"]
        if _text(f.get("平台")) != "快手" or _text(f.get("交付状态")) != "待交付":
            continue
        start = _text(f.get("订单审核时间"))
        if not start.isdigit() or len(start) != 13:
            continue
        start = int(start)
        author, _, item = _text(f.get("达人ID_商品ID")).partition("_")
        product = _text(f.get("商品ID")) or item
        if item and item != product:
            continue
        for uid in (author, _text(f.get("达人UID")), _text(f.get("达人ID"))):
            eligible = [r for r in by_pair.get((uid, product), ())
                        if start <= r["发布日期"] <= start + DELIVERY_DAYS * 86400000]
            if eligible:
                video = min(eligible, key=lambda r: (r["发布日期"], r["视频ID"]))
                updates.append({"record_id": record["record_id"], "fields": {
                    "校验视频链接": video["视频链接"], "交付状态": "已交付",
                }})
                break
    return updates
