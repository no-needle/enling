"""分页只处理网关分配的分片，沿用首页登记的批次和业务日期。"""

from taskhub_core.runlog import get_logger

JOB_NAME = "kwaixiaodian_video_page"


def run(payload):
    from .src.workflow import _save_page
    return _save_page(payload, get_logger("kwaixiaodian_video_page"))
