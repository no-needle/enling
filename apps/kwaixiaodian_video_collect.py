"""手动采集入口。每个日期写入独立快照，完整批次才对飞书可见。"""

from common.envload import load_envs
from common.runlog import get_logger
from .registry import register

JOB_NAME = "kwaixiaodian_video_collect"


def run(payload):
    from kwaixiaodian.collect.repository import save_batch
    from kwaixiaodian.collect.video import _days
    load_envs("kwaixiaodian")
    info = payload.get("shop_info") or {}
    if not info.get("shop_key") or info.get("channel") not in ("快手", "快手小店"):
        raise ValueError("请在任务管理选择快手店铺和员工账号")
    days = _days(payload)
    # 网关显式协商拆页能力，旧 Server 和本地单次运行仍一次采完。
    return save_batch(info, days, payload.get("task_id", ""), get_logger(JOB_NAME),
                      paginate=payload.get("_paginate") is True)


def _run_page(payload):
    from kwaixiaodian.collect.repository import _save_page
    load_envs("kwaixiaodian")
    return _save_page(payload, get_logger("kwaixiaodian_video_page"))


register(JOB_NAME, run)
register("kwaixiaodian_video_page", _run_page)
