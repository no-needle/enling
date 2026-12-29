"""按店铺保存每日快照。批次完成后一次对下游可见，旧数据只读保留。"""

import os  # 首页读取每页大小，后续页沿用同一值。
import json  # MySQL JSON 保留数值与长字符串的类型。
from pathlib import Path  # 通过模块路径定位随包发布的 SQL。

from taskhub_collection.repository import save_records
from domains.kwai_video.snapshots import read_snapshots  # 兼容原调用方。
from taskhub_db import MysqlClient
from taskhub_gateway.lease import ensure_lease
from kwaixiaodian.collect.video import _read_page as read_page


def write_video(cur, batch, shop, day, number, rows, task_id):
    # 分片键包含日期，多个业务日都有第 1 页。账号只用于登录，业务范围按店铺隔离。
    save_records(cur, batch, f"{day}:{number}",
                 (([r["视频ID"], r["商品ID"]], r) for r in rows),
                 platform="kwaixiaodian", data_type="video", scope_key=shop, business_date=day,
                 task_id=task_id, schema_version=1, device_id=os.getenv("DEVICE_ID"), part_type="page" if number else "day")


def plan_pages(cur, batch, items, days, total):
    # 先将所有合法页登记，避免子任务误传页码或数量让批次提前完成。
    if items:
        cur.executemany("INSERT INTO collect_parts(batch_id,part_key,part_type,part_params,status) "
                        "VALUES(%s,%s,'page',%s,'pending')",
                        [(batch, f"{i['day']}:{i['number']}", json.dumps(i)) for i in items])
    cur.execute("UPDATE collect_batches SET expected_count=%s,total_parts=%s WHERE batch_id=%s "
                "AND status='running' AND success_parts=%s AND actual_count<=%s",
                (total, len(days)+len(items), batch, len(days), total))
    if cur.rowcount != 1:
        raise ValueError("采集日期或条数不完整")
    if not items:
        cur.execute("UPDATE collect_batches SET status='complete',finished_at=NOW() WHERE batch_id=%s "
                    "AND actual_count=expected_count", (batch,))
        if cur.rowcount != 1:
            raise ValueError("实收条数与计划不一致")


def insert_rows(cur, batch, day, rows):
    # 快照主键拒绝不同页重复的视频与商品组合，避免去重后仍把残缺批次当作完成。
    if rows:
        cur.executemany("INSERT INTO kwai_video_snapshots(batch_id,business_date,video_id,item_id,fields_json) "
                        "VALUES(%s,%s,%s,%s,%s)",
                        [(batch, day, r["视频ID"], r["商品ID"], json.dumps(r, ensure_ascii=False)) for r in rows])



from kwaixiaodian import client as _platform_client

# 按实际加载的 SDK 定位静态资源，避免依赖主仓库布局。
VIDEO_SCHEMA = Path(_platform_client.__file__).with_name("sql") / "video.sql"
