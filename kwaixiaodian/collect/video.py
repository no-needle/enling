"""对齐影刀 process7、process8 的自然日窗口和合作视频字段。"""

import os  # 读取单页上限及回溯天数。
import time  # 网络故障时退避，避免连续重试。
from datetime import date, datetime, timedelta, timezone  # 固定北京时间，避免跨时区错日。

import requests  # 区分网络异常与业务拒绝。

_CN = timezone(timedelta(hours=8))


def _days(payload):
    today = datetime.now(_CN).date()
    start, end = payload.get("start_date"), payload.get("end_date")
    if bool(start) != bool(end):
        raise ValueError("请同时填写 start_date 和 end_date")
    first = date.fromisoformat(start) if start else today - timedelta(days=int(os.getenv("KWAI_LOOKBACK_DAYS", "2")))
    last = date.fromisoformat(end) if end else today - timedelta(days=1)
    if not first <= last < today:
        raise ValueError("日期区间必须有效且早于今天")
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def _fields(item, day):
    # 指标顺序来自影刀「配置_合作视频输出字段」，结构缺失立即停止，不能把异常当成零成交。
    metrics = item["data"]
    ids = [item[k] for k in ("photoId", "itemId", "promoterId")]
    if not all(isinstance(v, (str, int)) and str(v).isdigit() for v in ids):
        raise ValueError("视频、商品或达人 ID 无效")
    video, goods, author = map(str, ids)
    return {
        "视频ID": video, "商品ID": goods, "达人ID": author,
        "视频标题": str(item.get("caption") or ""), "达人昵称": str(item.get("promoterNick") or ""),
        "发布日期": int(item["timeMillis"]), "采集日期": int(datetime.combine(day, datetime.min.time(), _CN).timestamp()*1000),
        "成交金额": metrics[3]["value"], "成交订单数": metrics[4]["value"], "退款金额": metrics[9]["value"],
        "商品链接": item.get("itemUrl") or "",
        "视频链接": f"https://syt.kwaixiaodian.com/zones/short-video/cooperation/detail?photoId={video}&itemId={goods}",
    }


def _page(client, day, number, size):
    previous = (day - timedelta(days=1)).isoformat()
    yesterday = datetime.now(_CN).date() - timedelta(days=1)
    retries = max(0, min(5, int(os.getenv("KWAI_MAX_RETRIES", "3"))))
    for attempt in range(retries + 1):
        try:
            return client.photo_list(
                page_num=number, page_size=size, current_start=day.isoformat(), current_end=day.isoformat(),
                compare_start=previous, compare_end=previous,
                time_range="ONE_DAY" if day == yesterday else "CUSTOMIZED_DAY",
            )["data"]
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
            if attempt == retries or (exc.response is not None and exc.response.status_code < 500):
                raise
            time.sleep(2**attempt)


def _read_page(client, day, number, size, expected=None):
    # 快手返回 total 为记录数。末页可不足一页，其他页提前截断会让汇总静默丢数据。
    data = _page(client, day, number, size)
    total = int(data["total"])
    items = data["data"]
    if total < 0 or (expected is not None and total != expected):
        raise ValueError("快手总数发生变化，请重新采集整批")
    if not isinstance(items, list) or len(items) != min(size, total - (number - 1) * size):
        raise ValueError("快手分页条数异常")
    rows = [_fields(item, day) for item in items]
    if len({(r["视频ID"], r["商品ID"]) for r in rows}) != len(rows):
        raise ValueError("快手分页重复")
    return total, rows


def _collect_day(client, day):
    size = max(1, min(100, int(os.getenv("KWAI_PAGE_SIZE", "100"))))
    rows = {}
    total = None
    number = 1
    while total is None or len(rows) < total:
        data = _page(client, day, number, size)
        count = int(data["total"])
        items = data["data"]
        if count < 0 or (total is not None and count != total) or not isinstance(items, list):
            raise ValueError("快手返回总数变化或分页格式异常")
        total = count
        if not items and len(rows) < total:
            raise ValueError("快手分页提前结束")
        for item in items:
            row = _fields(item, day)
            key = row["视频ID"], row["商品ID"]
            if key in rows or len(rows) >= total:
                raise ValueError("快手分页重复或超出总数，请重新采集")
            rows[key] = row
        number += 1
    return list(rows.values())
