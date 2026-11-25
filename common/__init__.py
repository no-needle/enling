# -*- coding: utf-8 -*-
"""公共能力命名空间：飞书 / 浏览器 / MySQL / 云码 / 短信接码 / 任务队列等。

业务库（``doudian``、``bianjie``…）与任务入口（``apps``）从这里 import，例如::

    from common.feishu import BitableClient
    from common.browser import NetworkListener
    from common.db import MysqlClient
    from common.jfbym import JfbymClient
    from common.sms import wait_sms_code
    from common.taskhub import TaskHubClient
    from common.envload import load_envs
"""

from .defaults import DEFAULT_CDP_URL, resolve_cdp_url
from .envload import load_envs, load_envs_for_job, repo_root
from .runlog import ensure_run_log, get_logger

__all__ = [
    "DEFAULT_CDP_URL",
    "ensure_run_log",
    "get_logger",
    "load_envs",
    "load_envs_for_job",
    "repo_root",
    "resolve_cdp_url",
]
