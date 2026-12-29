"""手动采集入口。每个日期写入独立快照，完整批次才对飞书可见。"""

from taskhub_core.runlog import get_logger

JOB_NAME = "kwaixiaodian_video_collect"


def run(payload):
    from .src.workflow import save_batch
    from domains.kwai_video.dates import _days
    info = payload.get("shop_info") or {}
    if not info.get("shop_key") or info.get("channel") not in ("快手", "快手小店"):
        raise ValueError("请在任务管理选择快手店铺和员工账号")
    days = _days(payload)
    # 网关显式协商拆页能力，旧 Server 和本地单次运行仍一次采完。
    return save_batch(info, days, payload.get("task_id", ""), get_logger(JOB_NAME),
                      paginate=payload.get("_paginate") is True)
