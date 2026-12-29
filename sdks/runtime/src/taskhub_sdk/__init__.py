"""应用运行接口。加载本包不会导入任何业务平台。"""

# 工作区各 SDK 分目录维护同一命名空间，安装后文件由 pip 合并到同一包。
from pkgutil import extend_path  # 仅扩展当前包的搜索路径，不改写整个进程的 sys.path。
from pathlib import Path as _SourcePath  # 只在源码工作区合并分散的包，已安装版本不得混入其他目录。
if _SourcePath(__file__).resolve().parents[1].parts[-3:] == ("sdks", "runtime", "src"):
    __path__ = extend_path(__path__, __name__)

from pathlib import Path  # 定位工作区与安装目录。


def _workspace_root():
    """仅在开发安装中跨过 sdks/runtime/src 三层，设备上使用平铺包根目录。"""
    base = Path(__file__).resolve().parents[1]
    return base.parents[2] if base.parts[-3:] == ("sdks", "runtime", "src") else base
