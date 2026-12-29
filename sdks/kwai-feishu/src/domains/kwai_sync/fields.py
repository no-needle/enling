"""快手同步共享字段归一化和视频业务键。"""

def text(value):
    if isinstance(value, list):
        return "".join(text(item) for item in value)
    if isinstance(value, dict):
        return text(value.get("text") or value.get("value") or value.get("link"))
    return "" if value is None else str(value).strip()


def video_key(fields):
    return tuple(text(fields.get(k)) for k in ("视频ID", "商品ID", "采集日期"))
