"""快手发样交付核验任务，独立运行时不需要浏览器或快手登录凭据。"""

from .registry import register
from .feishu_kwai.sync import _sync

JOB_NAME = "feishu_kwai_delivery_check"


def run(payload):
    return _sync(payload, delivery=True)


register(JOB_NAME, run)
