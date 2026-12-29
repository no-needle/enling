"""天猫上架模块。应用错误与任务日志。"""

from __future__ import annotations

from taskhub_core.runlog import get_logger


JOB_NAME = "tmall_publish"
logger = get_logger(JOB_NAME)


class AutoPublishError(RuntimeError):
    """天猫任务参数有误或发布步骤失败。"""
