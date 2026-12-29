"""保留旧 SDK 版本查询和执行接口，设备进程由独立运行层管理。"""

from taskhub_runtime.versions import (
    _python, _valid, _selection, _release, _versions, active_release, app_home,
    available_jobs, installed_versions,
)
from taskhub_runtime.engine import _execute_release


def execute_release(release, payload, *, renew=None, lease=None, packages=(), log_path=None):
    """传递已选版本的解释器，执行过程中不再查询激活指针。"""
    return _execute_release(release, payload, python=_python(release), renew=renew,
                            lease=lease, packages=packages, log_path=log_path)
