"""网关和执行端共用稳定任务标识，无需加载任何业务实现。"""

# 工作区各 SDK 分目录维护同一命名空间，安装后文件由 pip 合并到同一包。
from pkgutil import extend_path  # 仅扩展当前包的搜索路径，不改写整个进程的 sys.path。
from pathlib import Path as _SourcePath  # 只在源码工作区合并分散的包，已安装版本不得混入其他目录。
if _SourcePath(__file__).resolve().parents[1].parts[-3:] == ("sdks", "job-names", "src"):
    __path__ = extend_path(__path__, __name__)

PREPARE_PRODUCT_JOB = "feishu_prepare_product"

# 旧任务的租约和去重必须绑定同一个受信任的任务标识，不能接受表单自报的身份。
_SPLIT_JOB = "feishu_link_split"
