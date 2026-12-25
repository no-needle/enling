"""将生意通数据映射为影刀原表字段，日期均为毫秒，长 ID 始终按字符串比较。"""

from collections import defaultdict  # 一个达人可在同一商品下交付多条视频。


def _text(value):
    if isinstance(value, list):
        return "".join(_text(item) for item in value)
    if isinstance(value, dict):
        return _text(value.get("text") or value.get("value") or value.get("link"))
    return "" if value is None else str(value).strip()


def _key(fields):
    return tuple(_text(fields.get(k)) for k in ("视频ID", "商品ID", "采集日期"))


def _changes(rows, records):
    existing = {}
    for record in records:
        key = _key(record["fields"])
        if all(key):
            if key in existing:
                raise ValueError("飞书存在同日同视频同商品的重复记录，请先核对")
            existing[key] = record
    creates, updates = [], []
    seen = {}
    for row in rows:
        # 同一批请求内的新记录还不在飞书读取结果中，必须额外按业务键判重。
        key = _key(row)
        if not all(key):
            raise ValueError("视频、商品或采集日期缺失，无法安全写入")
        if key in seen:
            if seen[key] != row:
                raise ValueError("同一视频同日商品有冲突数据，请重新采集")
            continue
        seen[key] = row
        fields = dict(row)
        for k in ("视频链接", "商品链接"):
            if fields[k]:
                fields[k] = {"text": fields[k], "link": fields[k]}
            else:
                fields.pop(k)
        old = existing.get(_key(row))
        if old is None:
            creates.append({"fields": fields})
        elif any(_text(old["fields"].get(k)) != _text(v) for k, v in fields.items()):
            updates.append({"record_id": old["record_id"], "fields": fields})
    return creates, updates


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
                        if start <= r["发布日期"] <= start + 30 * 86400000]
            if eligible:
                video = min(eligible, key=lambda r: (r["发布日期"], r["视频ID"]))
                updates.append({"record_id": record["record_id"], "fields": {
                    "校验视频链接": video["视频链接"], "交付状态": "已交付",
                }})
                break
    return updates
