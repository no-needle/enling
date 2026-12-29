"""在完整快照内按视频、商品、日期防重，区分新增与更新。"""

from domains.kwai_sync.fields import text as _text, video_key as _key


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
