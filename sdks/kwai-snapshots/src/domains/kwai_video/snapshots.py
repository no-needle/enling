"""只读快手业务快照，供飞书核验与同步独立安装，不加载登录、翻页和采集写入流程。"""

import json  # 将旧表的字段文本还原为业务对象。
import os  # 根据设备配置选择统一快照或已有旧表。

from taskhub_collection.repository import read_latest
from .dates import _days


def read_snapshots(cur, shop, payload, delivery):
    """按批次窗口、指定日期或全店历史读取各日最新有效快照。"""

    if os.getenv("MYSQL_COLLECTION_DATABASE", "").strip():
        window = {}
        if not delivery and payload.get("batch_id"):
            window["batch_id"] = payload["batch_id"]
        elif not delivery or payload.get("start_date") or payload.get("end_date"):
            days = _days(payload)
            window.update(start_date=days[0], end_date=days[-1])
        return read_latest(cur, platform="kwaixiaodian", data_type="video", scope_key=shop, **window)

    # 全量核验可匹配更早发布的视频。视频同步只处理指定批次或日期。
    params = [shop]
    condition = ""
    if not delivery or payload.get("start_date") or payload.get("end_date"):
        if payload.get("batch_id") and not delivery:
            cur.execute("SELECT start_date,end_date FROM kwai_collect_batches "
                        "WHERE batch_id=%s AND shop_key=%s AND status='complete'", (payload["batch_id"], shop))
            batch = cur.fetchone()
            if not batch:
                raise ValueError("采集批次不存在、未完成或店铺不一致")
            begin, end = batch["start_date"], batch["end_date"]
        else:
            days = _days(payload)
            begin, end = days[0], days[-1]
        condition = " AND s.business_date BETWEEN %s AND %s"
        params.extend([begin, end])
    # 旧任务重试不能覆盖最近一次复核，包括新批次该日为零条的情形。
    cur.execute("""
        SELECT s.fields_json FROM kwai_video_snapshots s
        JOIN kwai_collect_batches b ON b.batch_id=s.batch_id
        WHERE b.shop_key=%s AND b.status='complete' """ + condition + """
        AND NOT EXISTS (SELECT 1 FROM kwai_collect_batches n WHERE n.shop_key=b.shop_key
          AND n.status='complete' AND n.seq>b.seq AND s.business_date BETWEEN n.start_date AND n.end_date)
    """, tuple(params))
    return [json.loads(r["fields_json"]) for r in cur.fetchall()]
