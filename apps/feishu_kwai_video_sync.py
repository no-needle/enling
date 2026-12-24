"""快手合作视频同步任务，独立运行时不需要浏览器或快手登录凭据。"""

from .registry import register
from .feishu_kwai.sync import _sync

JOB_NAME = "feishu_kwai_video_sync"


def run(payload):
    return _sync(payload, delivery=False)


register(JOB_NAME, run)
