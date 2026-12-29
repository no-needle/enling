"""平台 SDK 的安装入口。独立 wheel 仅包含清单声明的模块。"""

# 工作区各 SDK 分目录维护同一命名空间，安装后文件由 pip 合并到同一包。
from pkgutil import extend_path  # 仅扩展当前包的搜索路径，不改写整个进程的 sys.path。
from pathlib import Path as _SourcePath  # 只在源码工作区合并分散的包，已安装版本不得混入其他目录。
if _SourcePath(__file__).resolve().parents[1].parts[-3:] == ("sdks", "pdd-publish", "src"):
    __path__ = extend_path(__path__, __name__)

from ._api import *  # 由平台的 __all__ 限定公开接口，避免重复维护两份名单。
from ._api import __all__

# 兼容模块不在发行清单中，独立 wheel 永远不需要调用其他应用。
from pathlib import Path  # 按本包所在目录确认是否存在开发期旧入口。
if Path(__file__).with_name("_workspace.py").is_file():
    from importlib import import_module  # 仅在工作区加载旧接口，避免发行依赖反向指向应用。
    _legacy = import_module(__name__ + "._workspace")
    if hasattr(_legacy, "__getattr__"):
        __getattr__ = _legacy.__getattr__
