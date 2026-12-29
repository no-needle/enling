"""平台 SDK 的安装入口。独立 wheel 仅包含清单声明的模块。"""

from ._api import *  # 由平台的 __all__ 限定公开接口，避免重复维护两份名单。
from ._api import __all__

# 兼容模块不在发行清单中，独立 wheel 永远不需要调用其他应用。
from pathlib import Path  # 按本包所在目录确认是否存在开发期旧入口。
if Path(__file__).with_name("_workspace.py").is_file():
    from importlib import import_module  # 仅在工作区加载旧接口，避免发行依赖反向指向应用。
    _legacy = import_module(__name__ + "._workspace")
    if hasattr(_legacy, "__getattr__"):
        __getattr__ = _legacy.__getattr__
