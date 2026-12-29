"""只保留旧导入路径。历史安全声明随设备契约交付，签名识别归运行层。"""

from taskhub_contracts.legacy_policy import _OLD_READY, _OLD_TRIAL, _SPLIT_ID, _missing_split_settings
from taskhub_runtime.adapter import _plugins, _signed


def _split_ready():
    # 延迟导入避免兼容入口和就绪策略互相初始化。
    from .policies import _ready
    return _ready({"app_id": _SPLIT_ID})
