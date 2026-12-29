"""拼多多利润采集工作区包。

后续只在当前目录扩展业务实现；applications 目录中的 ``pdd_crawler`` 仅作为
恩零 任务名到本包的薄桥接。
"""

# 工作区各 SDK 分目录维护同一命名空间，安装后文件由 pip 合并到同一包。
from pkgutil import extend_path  # 仅扩展当前包的搜索路径，不改写整个进程的 sys.path。
from pathlib import Path as _SourcePath  # 只在源码工作区合并分散的包，已安装版本不得混入其他目录。
if _SourcePath(__file__).resolve().parents[2].parts[-3:] == ("sdks", "pdd-models", "src"):
    __path__ = extend_path(__path__, __name__)
