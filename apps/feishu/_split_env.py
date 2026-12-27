"""裂变任务与调度心跳共用配置检查。心跳仅读取文件，不把抖店环境变量注入其他任务。"""

import os  # 进程环境优先，与 load_envs 的非覆盖模式保持一致。

from dotenv import dotenv_values  # 解析配置文件，避免改变常驻调度进程的环境。
from common.envload import repo_root


def _missing_split_settings(env):
    required = ("MYSQL_COLLECTION_DATABASE", "MYSQL_HOST", "MYSQL_USER",
                "FEISHU_APP_ID", "FEISHU_APP_SECRET", "TASKHUB_TOKEN")
    missing = [key for key in required if not (env.get(key) or "").strip()]
    if not any((env.get(key) or "").strip() for key in ("FEISHU_LINK_APP_TOKEN", "DOUDIAN_FEISHU_APP_TOKEN")):
        missing.append("FEISHU_LINK_APP_TOKEN 或 DOUDIAN_FEISHU_APP_TOKEN")
    return missing


def _split_ready():
    env = dict(os.environ)
    try:
        for package in ("", "doudian", "apps/feishu"):
            for key, value in dotenv_values(repo_root() / package / ".env").items():
                if value is not None:
                    env.setdefault(key, value)
    except (OSError, UnicodeError, ValueError):
        # 异常配置只暂停本机领取裂变任务，不能中断其他任务心跳。
        return False
    return not _missing_split_settings(env)
