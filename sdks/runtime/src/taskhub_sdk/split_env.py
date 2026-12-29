"""保留旧调用方导入路径，历史规则只在兼容模块维护。"""

import os  # 旧调用方通过本模块读取进程环境。
from .legacy import _missing_split_settings, _split_ready
