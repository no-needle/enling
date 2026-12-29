"""平台 SDK 的安装入口。独立 wheel 仅包含清单声明的模块。"""

from ._api import *  # 由平台的 __all__ 限定公开接口，避免重复维护两份名单。
from ._api import __all__
